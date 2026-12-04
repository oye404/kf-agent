"""M15: conversation list/detail projections + message side effects.

Two failure modes this locks down:

* a message that does not update ``last_message_id / summary / unread`` — the
  reception list then shows rows with no preview, no timestamp and no badge;
* a list endpoint that returns the bare row — assignee name, participants, tags
  and read cursors are all blank in the UI even though the data exists.
"""

from __future__ import annotations

import pytest

from kf_agent.models.conversation import Conversation
from kf_agent.repositories import create_message


# --------------------------------------------------- message → conversation
@pytest.mark.asyncio
async def test_create_message_updates_conversation_projection(db_session):
    conv = Conversation(customer_name="张三", status=3, service_mode=3)
    db_session.add(conv)
    await db_session.flush()

    msg, created = await create_message(
        db_session,
        conversation_id=conv.id,
        client_msg_id="m-1",
        content="我充值的68块礼包没有到账",
        sender_type="customer",
    )
    assert created is True
    await db_session.refresh(conv)
    assert conv.last_message_id == msg.id
    assert conv.last_message_at is not None
    assert conv.last_active_at is not None
    assert conv.last_message_summary == "我充值的68块礼包没有到账"
    # Customer wrote → staff side has unread, customer side does not.
    assert conv.agent_unread_count == 1
    assert conv.customer_unread_count == 0


@pytest.mark.asyncio
async def test_ai_reply_bumps_customer_unread_only(db_session):
    conv = Conversation(customer_name="张三", status=3, service_mode=3)
    db_session.add(conv)
    await db_session.flush()

    await create_message(
        db_session,
        conversation_id=conv.id,
        client_msg_id="m-1",
        content="礼包没到账",
        sender_type="customer",
    )
    await create_message(
        db_session,
        conversation_id=conv.id,
        client_msg_id="m-2",
        content="已为您核实，正在补发",
        sender_type="ai",
    )
    await db_session.refresh(conv)
    assert conv.agent_unread_count == 1
    assert conv.customer_unread_count == 1
    assert conv.last_message_summary == "已为您核实，正在补发"


@pytest.mark.asyncio
async def test_idempotent_replay_does_not_double_count(db_session):
    conv = Conversation(customer_name="李四", status=3, service_mode=3)
    db_session.add(conv)
    await db_session.flush()

    await create_message(
        db_session,
        conversation_id=conv.id,
        client_msg_id="same",
        content="hello",
        sender_type="customer",
    )
    replay, created = await create_message(
        db_session,
        conversation_id=conv.id,
        client_msg_id="same",
        content="hello",
        sender_type="customer",
    )
    assert created is False
    await db_session.refresh(conv)
    assert conv.agent_unread_count == 1
    assert replay.id == conv.last_message_id


# ------------------------------------------------------------- list/detail API
async def _conversation(client, **overrides) -> dict:
    payload = {
        "customerId": 1,
        "customerName": "王五",
        "status": 3,
        "serviceMode": 3,
        **overrides,
    }
    response = await client.post("/api/dashboard/conversation/create", json=payload)
    assert response.json()["success"] is True, response.text
    return response.json()["data"]


@pytest.mark.asyncio
async def test_conversation_list_embeds_assignee_and_participants(create_crud_client):
    client = create_crud_client
    user = (
        await client.post(
            "/api/dashboard/user/create",
            json={"username": "agent1", "nickname": "客服小周", "password": "x", "userType": "employee"},
        )
    ).json()["data"]
    user_id = user.get("id") or user.get("userId")
    conv = await _conversation(client, currentAssigneeId=user_id)

    await client.post(
        "/api/dashboard/conversation/send_message",
        json={"conversationId": conv["id"], "content": "您好，我帮您查一下"},
    )

    payload = (await client.get("/api/dashboard/conversation/list")).json()["data"]
    row = next(r for r in payload["results"] if r["id"] == conv["id"])
    assert row["currentAssigneeId"] == user_id
    assert row["currentAssigneeName"] == "客服小周"
    assert row["lastMessageSummary"] == "您好，我帮您查一下"
    assert row["lastMessageId"]
    assert row["participants"] == []  # declared, just empty for this row
    assert row["customerUnreadCount"] == 1


@pytest.mark.asyncio
async def test_conversation_list_orders_by_last_activity(create_crud_client):
    client = create_crud_client
    first = await _conversation(client, customerName="先建")
    second = await _conversation(client, customerName="后建")

    # Touching the older conversation must move it to the top.
    await client.post(
        "/api/dashboard/conversation/send_message",
        json={"conversationId": first["id"], "content": "最新回复"},
    )
    rows = (await client.get("/api/dashboard/conversation/list")).json()["data"]["results"]
    ids = [r["id"] for r in rows]
    assert ids.index(first["id"]) < ids.index(second["id"])


@pytest.mark.asyncio
async def test_conversation_detail_returns_tags(create_crud_client):
    client = create_crud_client
    conv = await _conversation(client)
    await client.post(
        "/api/dashboard/conversation/add_tag", json={"id": conv["id"], "tagIds": [7]}
    )

    detail = (await client.get(f"/api/dashboard/conversation/{conv['id']}")).json()["data"]
    assert [t["id"] for t in detail["tags"]] == [7]
    assert detail["customerName"] == "王五"
    assert "participants" in detail


@pytest.mark.asyncio
async def test_conversation_list_filters(create_crud_client):
    client = create_crud_client
    tagged = await _conversation(client, customerName="带标签的客户", status=2)
    await _conversation(client, customerName="另一个客户", status=3)
    await client.post(
        "/api/dashboard/conversation/add_tag", json={"id": tagged["id"], "tagIds": [9]}
    )

    by_status = (
        await client.get("/api/dashboard/conversation/list", params={"status": 2})
    ).json()["data"]["results"]
    assert [r["id"] for r in by_status] == [tagged["id"]]

    by_tag = (
        await client.get("/api/dashboard/conversation/list", params={"tagId": 9})
    ).json()["data"]["results"]
    assert [r["id"] for r in by_tag] == [tagged["id"]]

    by_keyword = (
        await client.get("/api/dashboard/conversation/list", params={"keyword": "带标签"})
    ).json()["data"]["results"]
    assert [r["id"] for r in by_keyword] == [tagged["id"]]

    by_tag_miss = (
        await client.get("/api/dashboard/conversation/list", params={"tagId": 404})
    ).json()["data"]["results"]
    assert by_tag_miss == []


@pytest.mark.asyncio
async def test_workbench_list_shape_matches_agent_conversation(create_crud_client):
    client = create_crud_client
    conv = await _conversation(client, customerName="工作台客户")
    await client.post(
        "/api/dashboard/conversation/add_tag", json={"id": conv["id"], "tagIds": [3]}
    )

    payload = (
        await client.get("/api/dashboard/conversation/conversations")
    ).json()["data"]["results"]
    row = next(r for r in payload if r["id"] == conv["id"])
    for key in (
        "customerName",
        "serviceMode",
        "priority",
        "currentAssigneeName",
        "lastMessageSummary",
        "customerUnreadCount",
        "agentUnreadCount",
        "customerOnline",
        "tags",
    ):
        assert key in row, key
    assert row["customerOnline"] is False
    assert [t["id"] for t in row["tags"]] == [3]


# ------------------------------------------------- CursorResult contract
@pytest.mark.asyncio
async def test_message_list_returns_a_cursor_page(create_crud_client):
    """``fetchAgentMessages`` reads ``results``/``cursor``/``hasMore``.

    A bare array made ``Array.isArray(payload.results)`` false, so both chat
    panes rendered "no messages" for conversations that had plenty.
    """
    client = create_crud_client
    conv = (
        await client.post(
            "/api/dashboard/conversation/create",
            json={"customerName": "李四", "status": 3, "serviceMode": 3},
        )
    ).json()["data"]

    for index in range(5):
        await client.post(
            "/api/dashboard/conversation/send_message",
            json={
                "conversationId": conv["id"],
                "messageType": "text",
                "content": f"第{index}条",
                "clientMsgId": f"c-{index}",
            },
        )

    first = (
        await client.get(
            "/api/dashboard/conversation/message_list",
            params={"conversationId": conv["id"], "limit": 2},
        )
    ).json()
    assert first["success"] is True
    page = first["data"]
    assert isinstance(page["results"], list) and len(page["results"]) == 2
    assert page["hasMore"] is True
    # Newest window, ascending for rendering.
    assert [m["content"] for m in page["results"]] == ["第3条", "第4条"]
    assert page["cursor"] == str(page["results"][0]["id"])

    older = (
        await client.get(
            "/api/dashboard/conversation/message_list",
            params={"conversationId": conv["id"], "limit": 2, "cursor": page["cursor"]},
        )
    ).json()["data"]
    assert [m["content"] for m in older["results"]] == ["第1条", "第2条"]
    assert older["hasMore"] is True

    oldest = (
        await client.get(
            "/api/dashboard/conversation/message_list",
            params={"conversationId": conv["id"], "limit": 2, "cursor": older["cursor"]},
        )
    ).json()["data"]
    assert [m["content"] for m in oldest["results"]] == ["第0条"]
    assert oldest["hasMore"] is False
    assert oldest["cursor"] == ""


@pytest.mark.asyncio
async def test_message_list_projects_sender_and_read_state(create_crud_client):
    client = create_crud_client
    conv = (
        await client.post(
            "/api/dashboard/conversation/create",
            json={"customerName": "王五", "status": 3, "serviceMode": 3},
        )
    ).json()["data"]
    await client.post(
        "/api/dashboard/conversation/send_message",
        json={"conversationId": conv["id"], "messageType": "text", "content": "你好"},
    )

    page = (
        await client.get(
            "/api/dashboard/conversation/message_list",
            params={"conversationId": conv["id"]},
        )
    ).json()["data"]
    message = page["results"][0]
    for field in (
        "senderName",
        "sendStatus",
        "customerRead",
        "agentRead",
        "recalledAt",
        "clientMsgId",
    ):
        assert field in message, field
    assert message["senderName"]
