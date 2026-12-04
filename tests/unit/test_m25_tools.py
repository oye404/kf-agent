"""M25: agent-desk tool parity — tool_search, triage, ticket draft, analysis."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from kf_agent.models.conversation import Conversation
from kf_agent.repositories import create_message
from kf_agent.tools import ToolContext, get_tool
from kf_agent.tools.builtin import (
    AnalyzeConversationArgs,
    TicketDraftArgs,
    ToolSearchArgs,
    TriageRequestArgs,
    analyze_conversation,
    prepare_ticket_draft,
    tool_search,
    triage_service_request,
)


class TestRegistry:
    def test_tools_registered_read_only(self):
        for name in (
            "tool_search",
            "triage_service_request",
            "prepare_ticket_draft",
            "analyze_conversation",
        ):
            spec = get_tool(name)
            assert spec is not None, name
            assert spec.risk_level.value == "read_only"

    def test_confirm_tool_is_write_and_gated(self):
        spec = get_tool("create_ticket_confirm")
        assert spec.risk_level.value == "write"
        assert spec.confirm_required is True
        assert spec.args_schema.model_json_schema()["required"] == ["title"]


@pytest.mark.asyncio
async def test_tool_search_filters():
    ctx = ToolContext()
    result = await tool_search(ToolSearchArgs(query="订单"), ctx)
    names = [item["name"] for item in result["tools"]]
    assert "query_order" in names
    for item in result["tools"]:
        haystack = f"{item['name']} {item['description']} {''.join(item['tags'])}"
        assert "订单" in haystack

    write_only = await tool_search(ToolSearchArgs(query="", risk_level="write"), ctx)
    assert {item["riskLevel"] for item in write_only["tools"]} == {"write"}


@pytest.mark.asyncio
async def test_tool_search_intersects_the_run_allow_list():
    ctx = ToolContext(allowed_tools=["query_order", "tool_search"])
    result = await tool_search(ToolSearchArgs(query="", limit=20), ctx)
    assert {item["name"] for item in result["tools"]} == {"query_order", "tool_search"}

    nothing = await tool_search(ToolSearchArgs(query="ticket"), ctx)
    assert nothing == {"count": 0, "tools": []}


@pytest.mark.asyncio
async def test_tool_search_ranks_by_relevance_and_caps_top_k():
    ctx = ToolContext()
    result = await tool_search(ToolSearchArgs(query="ticket", limit=2), ctx)
    assert result["count"] > 2
    assert len(result["tools"]) == 2
    # Name hits outrank description/tag hits.
    assert "ticket" in result["tools"][0]["name"].lower()


@pytest.mark.asyncio
async def test_triage_classifies_refund():
    result = await triage_service_request(
        TriageRequestArgs(issue="我充值的68块钱礼包一直没到账，马上给我退款！"), ToolContext()
    )
    assert result["category"] in ("refund", "fulfillment")
    assert result["urgency"] == "urgent"
    assert result["queue"]


@pytest.mark.asyncio
async def test_triage_general_falls_back():
    result = await triage_service_request(TriageRequestArgs(issue="你们几点上班"), ToolContext())
    assert result["category"] == "general"
    assert result["nextAction"] == "answer_from_knowledge"


@pytest.mark.asyncio
async def test_triage_result_is_stored_on_the_agent_run(db_session):
    from kf_agent.models.agent import AgentRun

    run = AgentRun(
        conversation_id=1, ai_agent_id=1, agent_revision_id=1, source_message_id=1
    )
    db_session.add(run)
    await db_session.flush()

    result = await triage_service_request(
        TriageRequestArgs(issue="礼包没到账，马上处理！"),
        ToolContext(session=db_session, agent_run_id=run.id),
    )
    assert result["intent"] == result["category"]
    assert result["route"] == result["queue"]
    assert result["reason"]

    stored = json.loads(run.triage_result)
    assert stored["intent"] == result["intent"]
    assert stored["urgency"] == "urgent"
    assert stored["route"]
    assert stored["reason"]


@pytest.mark.asyncio
async def test_ticket_draft_does_not_touch_db(db_session):
    ctx = ToolContext(session=db_session, conversation_id=3)
    result = await prepare_ticket_draft(
        TicketDraftArgs(summary="礼包未到账", order_no="SO-1", customer_request="补发"),
        ctx,
    )
    assert result["draft"] is True
    assert "SO-1" in result["description"]
    assert result["suggestedQueue"] == "订单履约组"

    from kf_agent.models.ticket import Ticket

    assert (await db_session.execute(select(Ticket))).scalars().all() == []


# ------------------------------------------------------ create_ticket_confirm
@pytest.mark.asyncio
async def test_ticket_confirm_waits_for_hitl_and_never_leaves_dirt(db_session):
    from kf_agent.models.ticket import Ticket
    from kf_agent.tools import STATUS_CONFIRM, STATUS_OK, PolicyGuard, ToolDispatcher

    dispatcher = ToolDispatcher(session=db_session, guard=PolicyGuard())
    ctx = ToolContext(
        session=db_session,
        conversation_id=7,
        # Redis-backed idempotency survives between runs, so pin a unique key.
        idempotency_key=f"hitl-{uuid.uuid4()}",
    )

    pending = await dispatcher.execute(
        "create_ticket_confirm",
        {"title": "礼包未到账", "description": "客户反馈 68 元礼包未到账", "order_no": "SO-1"},
        ctx,
    )
    assert pending.status == STATUS_CONFIRM
    assert (await db_session.execute(select(Ticket))).scalars().all() == []

    approved = await dispatcher.execute(
        "create_ticket_confirm",
        {"title": "礼包未到账", "description": "客户反馈 68 元礼包未到账", "order_no": "SO-1"},
        ctx,
        confirmed=True,
    )
    assert approved.status == STATUS_OK, approved.content
    ticket = (await db_session.execute(select(Ticket))).scalars().one()
    assert ticket.conversation_id == 7
    assert "SO-1" in ticket.description
    assert approved.result["ticketNo"] == ticket.ticket_no


@pytest.mark.asyncio
async def test_analyze_conversation_counts_senders(db_session):
    conv = Conversation(customer_name="张三")
    db_session.add(conv)
    await db_session.flush()
    await create_message(
        db_session, conversation_id=conv.id, client_msg_id="c1", content="在吗", sender_type="customer"
    )
    await create_message(
        db_session, conversation_id=conv.id, client_msg_id="a1", content="在的", sender_type="ai"
    )
    result = await analyze_conversation(
        AnalyzeConversationArgs(), ToolContext(session=db_session, conversation_id=conv.id)
    )
    assert result["found"] is True
    assert result["messageCount"] == 2
    assert result["senderCounts"] == {"customer": 1, "ai": 1}
    assert result["lastCustomerMessage"] == "在吗"


@pytest.mark.asyncio
async def test_analyze_conversation_without_context():
    result = await analyze_conversation(AnalyzeConversationArgs(), ToolContext())
    assert result == {"found": False, "reason": "no_conversation_context"}
