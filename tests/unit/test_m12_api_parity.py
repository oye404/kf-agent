"""M12: API surface — dashboard CRUD, governance endpoints, webhooks, support."""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.asyncio


async def test_store_backed_crud_roundtrip(create_crud_client):
    client = create_crud_client
    created = await client.post("/api/dashboard/tag/create", json={"name": "VIP", "color": "#f00"})
    body = created.json()
    assert body["success"] is True
    tag_id = body["data"]["id"]

    listed = await client.get("/api/dashboard/tag/list", params={"page": 1, "limit": 10})
    data = listed.json()["data"]
    assert data["page"]["total"] == 1
    assert data["results"][0]["name"] == "VIP"
    assert data["results"][0]["color"] == "#f00"

    updated = await client.post(
        "/api/dashboard/tag/update", json={"id": tag_id, "name": "SVIP"}
    )
    assert updated.json()["data"]["name"] == "SVIP"

    status = await client.post(
        "/api/dashboard/tag/update_status", json={"id": tag_id, "status": 1}
    )
    assert status.json()["data"]["status"] == 1

    detail = await client.get(f"/api/dashboard/tag/{tag_id}")
    assert detail.json()["data"]["id"] == tag_id

    deleted = await client.post("/api/dashboard/tag/delete", json={"id": tag_id})
    assert deleted.json()["data"]["deleted"] is True
    missing = await client.get(f"/api/dashboard/tag/{tag_id}")
    assert missing.json()["success"] is False


async def test_table_backed_customer_crud(create_crud_client):
    client = create_crud_client
    created = await client.post(
        "/api/dashboard/customer/create",
        json={"name": "张三", "primaryMobile": "13800000002"},
    )
    body = created.json()
    assert body["success"] is True, body
    customer_id = body["data"]["id"]
    assert body["data"]["primaryMobile"] == "13800000002"

    listed = await client.get("/api/dashboard/customer/list")
    assert listed.json()["data"]["page"]["total"] == 1

    detail = await client.get(f"/api/dashboard/customer/{customer_id}")
    assert detail.json()["data"]["name"] == "张三"


async def test_tool_governance_endpoints(create_crud_client):
    client = create_crud_client
    listing = await client.get("/api/dashboard/tool/list")
    specs = listing.json()["data"]
    names = {s["name"] for s in specs}
    assert {"query_order", "query_inventory", "create_ticket"} <= names
    assert all("requiresConfirmation" in s for s in specs)

    agent = await client.post("/api/dashboard/ai-agent/create", json={"name": "客服助手"})
    agent_id = agent.json()["data"]["id"]

    policy = await client.put(
        "/api/dashboard/tool/policy",
        json={"agentId": agent_id, "policy": {"disabled": ["create_ticket"]}},
    )
    assert policy.json()["data"]["policy"]["disabled"] == ["create_ticket"]

    listing = await client.get("/api/dashboard/tool/list", params={"agentId": agent_id})
    by_name = {s["name"]: s for s in listing.json()["data"]}
    assert by_name["create_ticket"]["enabled"] is False

    denied = await client.post(
        "/api/dashboard/tool/invoke",
        json={"tool": "create_ticket", "arguments": {"title": "x"}, "policy": {"disabled": ["create_ticket"]}},
    )
    assert denied.json()["data"]["status"] == "denied"

    confirm = await client.post(
        "/api/dashboard/tool/invoke",
        json={"tool": "create_ticket", "arguments": {"title": "礼包未到账"}},
    )
    assert confirm.json()["data"]["requireConfirm"] is True


async def test_ai_agent_publish_creates_revision(create_crud_client):
    client = create_crud_client
    agent = await client.post(
        "/api/dashboard/ai-agent/create",
        json={"name": "礼包客服", "systemPrompt": "你是客服", "maxSteps": 4},
    )
    agent_id = agent.json()["data"]["id"]

    published = await client.post("/api/dashboard/ai-agent/publish", json={"id": agent_id})
    data = published.json()["data"]
    assert data["revision"] == 1
    assert data["revisionId"]

    revisions = await client.get(f"/api/dashboard/ai-agent/{agent_id}/revision/list")
    assert len(revisions.json()["data"]) == 1
    assert revisions.json()["data"][0]["status"] == "published"


async def test_workflow_validate_rejects_unknown_node(create_crud_client):
    client = create_crud_client
    bad = await client.post(
        "/api/dashboard/ai-workflow/validate",
        json={
            "definition": {
                "nodes": [{"id": "n1", "type": "llm_reply"}, {"id": "n2", "type": "not_a_node"}],
                "edges": [{"sourceNodeID": "n1", "targetNodeID": "n2"}],
            }
        },
    )
    data = bad.json()["data"]
    assert data["valid"] is False
    assert any("unknown node type" in e["message"] for e in data["errors"])

    specs = (await client.get("/api/dashboard/ai-workflow/node-spec/list")).json()["data"]
    assert isinstance(specs, list) and len(specs) >= 8
    # The palette reads `title` / `riskLevel`, not the internal `label` / `risk`.
    assert all("title" in spec and spec["riskLevel"] in ("low", "medium", "high") for spec in specs)
    assert {"trigger", "control", "ai", "business", "utility"} >= {
        spec["category"] for spec in specs
    } - {"control"}


async def test_knowledge_faq_import_and_lexical_search(create_crud_client, monkeypatch):
    from kf_agent.knowledge import service as knowledge_service

    async def no_embedding(texts):
        return None

    monkeypatch.setattr(knowledge_service, "aembed", no_embedding)

    client = create_crud_client
    kb = await client.post(
        "/api/dashboard/knowledge-base/create", json={"name": "售后知识库"}
    )
    kb_id = kb.json()["data"]["id"]

    imported = await client.post(
        "/api/dashboard/knowledge-faq/import",
        json={
            "knowledgeBaseId": kb_id,
            "items": [
                {"question": "礼包多久到账", "answer": "充值礼包一般 5 分钟内到账，超时请联系客服。"}
            ],
        },
    )
    assert imported.json()["data"]["imported"] == 1

    search = await client.post(
        "/api/dashboard/knowledge-retrieve/debug/search",
        json={"query": "礼包多久到账", "knowledgeBaseId": kb_id},
    )
    hits = search.json()["data"]["hits"]
    assert hits and "5 分钟" in hits[0]["text"]


async def test_dashboard_overview(create_crud_client):
    """Shape must match ``DashboardOverview`` (summary/charts/agent/ai stats)."""
    client = create_crud_client
    await client.post("/api/dashboard/customer/create", json={"name": "李四"})
    await client.post(
        "/api/dashboard/conversation/create",
        json={"customerName": "李四", "status": 1, "serviceMode": 3},
    )
    overview = await client.get("/api/dashboard/dashboard/overview?range=7d")
    data = overview.json()["data"]
    assert data["range"] == "7d"
    for block in ("summary", "conversationStats", "agentStats", "aiStats", "alerts", "quickLinks"):
        assert block in data, block
    assert data["summary"]["todayNewConversations"] == 1
    assert data["summary"]["pendingDispatchConversations"] == 0
    assert len(data["conversationStats"]["trend"]) == 7
    labels = {item["label"] for item in data["conversationStats"]["statusDistribution"]}
    assert labels == {"AI接待中", "待接入", "处理中", "已关闭"}
    assert isinstance(data["alerts"], list) and isinstance(data["quickLinks"], list)


async def test_telegram_webhook_end_to_end(create_crud_client, monkeypatch):
    from kf_agent.llm import gateway

    monkeypatch.setattr(gateway, "is_configured", lambda: False)

    client = create_crud_client
    response = await client.post(
        "/api/third/telegram/webhook",
        json={
            "message": {
                "message_id": 1001,
                "from": {"id": 555},
                "chat": {"id": 555},
                "text": "我的礼包没到账",
            }
        },
    )
    data = response.json()["data"]
    assert data["conversationId"] > 0
    assert data["reply"]

    # Same provider message id must be idempotent.
    repeat = await client.post(
        "/api/third/telegram/webhook",
        json={
            "message": {
                "message_id": 1001,
                "from": {"id": 555},
                "chat": {"id": 555},
                "text": "我的礼包没到账",
            }
        },
    )
    assert repeat.json()["data"].get("duplicate") is True


async def test_file_upload_endpoint(create_crud_client, visitor_auth_headers):
    client = create_crud_client
    async with client.test_factory() as session:
        from kf_agent.models.conversation import Conversation

        conv = Conversation(
            customer_id=7777, customer_name="张三", status=1, service_mode=3
        )
        session.add(conv)
        await session.commit()
    files = {"file": ("note.txt", b"hello", "text/plain")}
    response = await client.post(
        "/api/message/upload_attachment",
        headers=visitor_auth_headers,
        data={"conversationId": str(conv.id)},
        files=files,
    )
    data = response.json()["data"]
    # ``ImAsset``: the widget reads fileName/fileSize/mimeType plus the url.
    assert data["fileSize"] == 5
    assert data["filename"] == "note.txt"
    assert data["mimeType"] == "text/plain"
    assert data["assetId"]
    assert data["storageKey"].endswith(".txt")
    assert data["url"].startswith("/uploads/")
    assert data["id"] > 0


async def test_route_surface_has_no_missing_agent_desk_paths():
    """Guard: the coverage script must report zero missing routes."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "api_coverage.py"), "--json"],
        capture_output=True,
        text=True,
        cwd=root,
    )
    payload = json.loads(result.stdout)
    assert payload["missing"] == [], payload["missing"]


async def test_resume_checkpoint_executes_tool_once(db_session):
    """Approving a checkpoint runs the write tool exactly once, then replies."""
    from sqlalchemy import select

    from kf_agent.agent.hitl import HITLService
    from kf_agent.api.message import _resume_checkpoint
    from kf_agent.models.conversation import Conversation
    from kf_agent.models.message import Message
    from kf_agent.models.ticket import Ticket

    conversation = Conversation(
        customer_id=1, customer_name="张三", status=3, service_mode=3,
        customer_unread_count=0, agent_unread_count=0,
        ai_reply_rounds=0,
    )
    db_session.add(conversation)
    await db_session.flush()

    service = HITLService(db_session)
    await service.create_checkpoint(
        conversation_id=conversation.id,
        agent_run_id=None,
        source_message_id=None,
        tool_name="create_ticket",
        tool_args={"title": "礼包未到账", "description": "订单已支付未发放"},
    )

    resumed = await _resume_checkpoint(db_session, conversation.id, True, "确认")
    assert resumed["executed"] is True
    assert "工单号" in resumed["text"]

    tickets = (await db_session.execute(select(Ticket))).scalars().all()
    assert len(tickets) == 1
    messages = (await db_session.execute(select(Message))).scalars().all()
    assert any(m.sender_type == "ai" and "工单号" in m.content for m in messages)

    # A second approval has nothing pending.
    assert await _resume_checkpoint(db_session, conversation.id, True, "确认") is None


async def test_rejected_checkpoint_does_not_execute(db_session):
    from sqlalchemy import select

    from kf_agent.agent.hitl import HITLService
    from kf_agent.api.message import _resume_checkpoint
    from kf_agent.models.conversation import Conversation
    from kf_agent.models.ticket import Ticket

    conversation = Conversation(
        customer_id=2, customer_name="李四", status=3, service_mode=3,
        customer_unread_count=0, agent_unread_count=0,
        ai_reply_rounds=0,
    )
    db_session.add(conversation)
    await db_session.flush()
    await HITLService(db_session).create_checkpoint(
        conversation_id=conversation.id,
        agent_run_id=None,
        source_message_id=None,
        tool_name="create_ticket",
        tool_args={"title": "x"},
    )
    resumed = await _resume_checkpoint(db_session, conversation.id, False, "取消")
    assert resumed["executed"] is False
    assert (await db_session.execute(select(Ticket))).scalars().all() == []


async def test_mcp_endpoints_report_config_errors(create_crud_client):
    """MCP servers without runtime config must fail loudly, not pretend to work."""
    client = create_crud_client
    created = await client.post(
        "/api/dashboard/mcp/create", json={"name": "本地工具服务", "transport": "stdio"}
    )
    server_id = created.json()["data"]["id"]

    listed = await client.post("/api/dashboard/mcp/list_tools", json={"serverId": server_id})
    payload = listed.json()
    # The client reads a bare array and toasts the message on failure, so an
    # unconfigured server has to be a *failed* result, not an empty array.
    assert payload["success"] is False
    assert "not configured" in payload["message"]

    probe = await client.post("/api/dashboard/mcp/test_connection", json={"serverId": server_id})
    assert probe.json()["data"]["connected"] is False

    called = await client.post(
        "/api/dashboard/mcp/call_tool",
        json={"serverId": server_id, "tool": "echo", "arguments": {}},
    )
    assert called.json()["success"] is False


async def test_mcp_catalog_lists_builtin_tools(create_crud_client):
    client = create_crud_client
    catalog = await client.get("/api/dashboard/mcp/catalog")
    names = {item["name"] for item in catalog.json()["data"]}
    assert {"query_order", "create_ticket"} <= names
