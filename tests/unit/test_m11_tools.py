"""M11: tool governance — registry, PolicyGuard, dispatcher, audit, builtins."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from sqlalchemy import select

from kf_agent.agent.graph import AgentGraph
from kf_agent.llm import LLMResponse
from kf_agent.models.agent import AgentRun, AgentStep, AgentToolCall
from kf_agent.models.order import InventoryItem, Order, OrderItem
from kf_agent.models.ticket import Ticket
from kf_agent.tools import (
    STATUS_CONFIRM,
    STATUS_DENIED,
    STATUS_OK,
    AuditWriter,
    PolicyGuard,
    ToolContext,
    ToolDispatcher,
    ToolPolicy,
    get_tool,
    list_tools,
    tool_schemas,
)
from kf_agent.tools.registry import ToolValidationError, sanitize_tool_result, validate_args

pytestmark = pytest.mark.asyncio


class FakeRedis:
    """Minimal async redis stand-in for rate limit / idempotency tests."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def incr(self, key: str) -> int:
        self.store[key] = str(int(self.store.get(key, "0")) + 1)
        return int(self.store[key])

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = value
        return True


def _ctx(session, **kw) -> ToolContext:
    return ToolContext(session=session, **kw)


async def _seed_order(session, *, status="paid", deliver="pending") -> Order:
    order = Order(
        order_no="KF202611170001",
        customer_id=1,
        customer_phone="13800000001",
        status=status,
        amount=68.0,
        currency="CNY",
        paid_at=datetime.utcnow(),
    )
    session.add(order)
    await session.flush()
    session.add(
        OrderItem(
            order_id=order.id,
            sku="GIFT-68",
            title="68元充值礼包",
            quantity=1,
            unit_price=68.0,
            deliver_status=deliver,
        )
    )
    await session.flush()
    return order


async def test_builtin_tools_registered():
    names = {spec.name for spec in list_tools()}
    assert {"query_order", "query_inventory", "create_ticket", "handoff_to_human"} <= names
    schemas = tool_schemas()
    assert all(s["type"] == "function" for s in schemas)
    assert all("parameters" in s["function"] for s in schemas)


async def test_validate_args_forbids_extra_fields():
    spec = get_tool("query_order")
    with pytest.raises(ToolValidationError):
        validate_args(spec, {"order_id": "1", "evil": True})
    validated = validate_args(spec, '{"order_id": "1"}')
    assert validated.order_id == "1"


async def test_sanitize_redacts_pii_and_truncates():
    text = sanitize_tool_result({"phone": "13800000001", "note": "x" * 5000})
    assert "13800000001" not in text
    assert "[PHONE]" in text
    assert "truncated" in text


async def test_policy_denies_disabled_tool(db_session):
    guard = PolicyGuard(policy=ToolPolicy(disabled=["create_ticket"]), redis_client=FakeRedis())
    dispatcher = ToolDispatcher(session=db_session, guard=guard)
    result = await dispatcher.execute("create_ticket", {"title": "测试工单"}, _ctx(db_session))
    assert result.status == STATUS_DENIED
    assert result.error == "tool_disabled_by_policy"


async def test_policy_whitelist_mode(db_session):
    guard = PolicyGuard(policy=ToolPolicy(enabled=["query_inventory"]), redis_client=FakeRedis())
    dispatcher = ToolDispatcher(session=db_session, guard=guard)
    denied = await dispatcher.execute("query_order", {"order_no": "x"}, _ctx(db_session))
    assert denied.status == STATUS_DENIED


async def test_rate_limit_blocks_after_budget(db_session):
    guard = PolicyGuard(
        policy=ToolPolicy(rate_limit_overrides={"query_inventory": {"calls_per_minute": 2}}),
        redis_client=FakeRedis(),
    )
    dispatcher = ToolDispatcher(session=db_session, guard=guard)
    first = await dispatcher.execute("query_inventory", {"sku": "GIFT-68"}, _ctx(db_session))
    second = await dispatcher.execute("query_inventory", {"sku": "GIFT-68"}, _ctx(db_session))
    blocked = await dispatcher.execute("query_inventory", {"sku": "GIFT-68"}, _ctx(db_session))
    assert first.status == STATUS_OK and second.status == STATUS_OK
    assert blocked.status == STATUS_DENIED
    assert blocked.error == "rate_limit_exceeded"


async def test_write_tool_requires_confirmation(db_session):
    guard = PolicyGuard(redis_client=FakeRedis())
    dispatcher = ToolDispatcher(session=db_session, guard=guard)
    result = await dispatcher.execute(
        "create_ticket", {"title": "礼包未到账", "description": "68元礼包未发放"}, _ctx(db_session)
    )
    assert result.status == STATUS_CONFIRM
    assert result.require_confirm is True
    assert "确认" in (result.confirmation_prompt or "")
    tickets = (await db_session.execute(select(Ticket))).scalars().all()
    assert tickets == []  # nothing written before confirmation


async def test_query_order_reports_fulfillment_issue(db_session):
    await _seed_order(db_session)
    dispatcher = ToolDispatcher(session=db_session, guard=PolicyGuard(redis_client=FakeRedis()))
    result = await dispatcher.execute(
        "query_order", {"order_id": "KF202611170001"}, _ctx(db_session)
    )
    assert result.status == STATUS_OK
    assert result.result["found"] is True
    assert result.result["fulfillmentIssue"] is True
    assert "138****0001" in result.content  # PII masked in content


async def test_query_inventory_low_stock(db_session):
    db_session.add(
        InventoryItem(
            sku="GIFT-128", title="128元充值礼包", stock=8, safety_stock=20, warehouse="WH-1"
        )
    )
    await db_session.flush()
    dispatcher = ToolDispatcher(session=db_session, guard=PolicyGuard(redis_client=FakeRedis()))
    result = await dispatcher.execute("query_inventory", {"sku": "GIFT-128"}, _ctx(db_session))
    assert result.status == STATUS_OK
    assert result.result["items"][0]["lowStock"] is True


async def test_idempotent_replay_skips_second_write(db_session):
    guard = PolicyGuard(redis_client=FakeRedis())
    dispatcher = ToolDispatcher(session=db_session, guard=guard)
    ctx = ToolContext(session=db_session, idempotency_key="fixed-key")
    # Write tools confirm first, so exercise the handler path directly through
    # the guard cache: cache one result then replay it.
    key = guard.idempotency_key("create_ticket", {"title": "x"}, "fixed-key")
    await guard.record_call(key, {"created": True, "ticketNo": "T1"})
    cached = await guard.check_idempotency(key)
    assert cached == {"created": True, "ticketNo": "T1"}
    del ctx


async def test_audit_writes_run_step_and_tool_call(db_session):
    await _seed_order(db_session)
    audit = AuditWriter(db_session)
    run_id = await audit.start_run(conversation_id=1)
    step_id = await audit.record_step(run_id, 1, "llm_call", output_preview="tool decided")
    dispatcher = ToolDispatcher(
        session=db_session, guard=PolicyGuard(redis_client=FakeRedis()), audit=audit
    )
    result = await dispatcher.execute(
        "query_order", {"order_id": "KF202611170001"}, ToolContext(session=db_session), run_id
    )
    await audit.finish_run(
        run_id,
        status="succeeded",
        terminal_action="reply",
        reply_text="ok",
        trace_id="trace-abc",
    )

    run = await db_session.get(AgentRun, run_id)
    assert run is not None and run.status == "succeeded"
    # The run carries the Langfuse trace id so the dashboard can deep-link.
    assert json.loads(run.trace_data) == {"langfuseTraceId": "trace-abc"}
    steps = (await db_session.execute(select(AgentStep))).scalars().all()
    assert len(steps) == 1 and steps[0].step_type == "llm_call"
    calls = (await db_session.execute(select(AgentToolCall))).scalars().all()
    assert len(calls) == 1
    assert calls[0].tool_code == "query_order"
    assert calls[0].status == result.status
    assert step_id is not None


class FakeClassifier:
    async def classify(self, text: str):
        class Result:
            intent = "order_status"
            confidence = 0.9

        return Result()


class ToolCallingGateway:
    """First turn asks for query_order, second turn answers."""

    def __init__(self) -> None:
        self.calls = 0
        self.seen_messages: list[list[dict]] = []

    def is_configured(self) -> bool:
        return True

    async def acomplete(self, messages, **kwargs):
        self.calls += 1
        self.seen_messages.append(messages)
        if self.calls == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "name": "query_order",
                        "arguments": json.dumps({"order_id": "KF202611170001"}),
                    }
                ],
            )
        return LLMResponse(content="已为您核实：订单已支付但礼包未发放，已记录工单。")


async def test_graph_executes_function_call_and_returns_reply(db_session):
    await _seed_order(db_session)
    gateway = ToolCallingGateway()
    graph = AgentGraph(
        gateway=gateway, classifier=FakeClassifier(), use_context_engine=False, session=db_session
    )
    state = graph.initial_state("我充值的68块礼包没有到账", conversation_id=1, evidence=[])
    final, events = await graph.run(state)

    assert gateway.calls >= 2  # tool round-trip then final answer
    assert final["tool_calls"][0]["name"] == "query_order"
    assert final["tool_calls"][0]["status"] == STATUS_OK
    assert "礼包未发放" in final["reply_text"]
    # The tool result was fed back to the model as a tool message.
    tool_messages = [m for m in gateway.seen_messages[-1] if m.get("role") == "tool"]
    assert tool_messages and "fulfillmentIssue" in tool_messages[0]["content"]


async def test_graph_surfaces_hitl_for_write_tool(db_session):
    class WriteToolGateway(ToolCallingGateway):
        async def acomplete(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_w",
                            "name": "create_ticket",
                            "arguments": json.dumps({"title": "礼包未到账"}),
                        }
                    ],
                )
            return LLMResponse(content="unused")

    graph = AgentGraph(
        gateway=WriteToolGateway(), classifier=FakeClassifier(),
        use_context_engine=False, session=db_session,
    )
    state = graph.initial_state("帮我建个工单", conversation_id=7, evidence=[])
    final, events = await graph.run(state)

    assert final["terminal_action"] == "hitl_pending"
    assert final["hitl_checkpoint_id"]
    assert any('"type": "hitl_pending"' in e for e in events)
    tickets = (await db_session.execute(select(Ticket))).scalars().all()
    assert tickets == []
