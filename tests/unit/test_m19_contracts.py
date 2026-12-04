"""Cross-cutting contracts that are easy to invert silently.

Two classes of bug live here:

* **Status codes.** The Python mirror documented ``1=pending … 3=ai_receiving``
  while agent-desk and the web client use ``1=AI接待中 … 3=处理中``. Dispatching a
  conversation therefore parked it in "待接入" and every new AI conversation was
  born "处理中".
* **Nested payloads.** The support help-center walks ``.children`` and the
  workbench reads a ``CursorResult``; flat answers render as empty panes.
"""

from __future__ import annotations

import pytest

from kf_agent.domain.conversation_status import ConversationStatus


async def _post(client, path: str, body: dict) -> dict:
    return (await client.post(path, json=body)).json()


async def _get(client, path: str, **query) -> dict:
    params = {k: v for k, v in query.items() if v is not None}
    return (await client.get(path, params=params)).json()


@pytest.mark.asyncio
async def test_assign_and_close_use_the_shared_status_codes(create_crud_client):
    client = create_crud_client
    conv = (
        await _post(
            client,
            "/api/dashboard/conversation/create",
            {"customerName": "周八", "status": ConversationStatus.AI_SERVING, "serviceMode": 3},
        )
    )["data"]

    assigned = await _post(
        client, "/api/dashboard/conversation/assign", {"id": conv["id"], "assigneeId": 7}
    )
    assert assigned["data"]["status"] == ConversationStatus.ACTIVE

    closed = await _post(
        client, "/api/dashboard/conversation/close", {"id": conv["id"], "reason": "done"}
    )
    assert closed["data"]["status"] == ConversationStatus.CLOSED

    detail = (await _get(client, f"/api/dashboard/conversation/{conv['id']}"))["data"]
    assert detail["status"] == ConversationStatus.CLOSED


@pytest.mark.asyncio
async def test_status_labels_match_the_web_enum(create_crud_client):
    client = create_crud_client
    for status in (
        ConversationStatus.AI_SERVING,
        ConversationStatus.PENDING,
        ConversationStatus.ACTIVE,
        ConversationStatus.CLOSED,
    ):
        await _post(
            client,
            "/api/dashboard/conversation/create",
            {"customerName": f"c{status}", "status": status, "serviceMode": 3},
        )

    overview = (await _get(client, "/api/dashboard/dashboard/overview?range=today"))["data"]
    counts = {item["label"]: item["count"] for item in overview["conversationStats"]["statusDistribution"]}
    assert counts["AI接待中"] == 1
    assert counts["待接入"] == 1
    assert counts["处理中"] == 1
    assert counts["已关闭"] == 1
    assert overview["summary"]["pendingDispatchConversations"] == 1


@pytest.mark.asyncio
async def test_recall_sets_the_recalled_timestamp(create_crud_client):
    client = create_crud_client
    conv = (
        await _post(
            client,
            "/api/dashboard/conversation/create",
            {"customerName": "吴九", "status": ConversationStatus.ACTIVE, "serviceMode": 3},
        )
    )["data"]
    sent = await _post(
        client,
        "/api/dashboard/conversation/send_message",
        {"conversationId": conv["id"], "messageType": "text", "content": "发错了"},
    )
    message_id = sent["data"]["messageId"]

    await _post(client, "/api/dashboard/conversation/recall_message", {"messageId": message_id})
    page = (
        await _get(client, "/api/dashboard/conversation/message_list", conversationId=conv["id"])
    )["data"]
    message = next(m for m in page["results"] if m["id"] == message_id)
    assert message["content"] == "[消息已撤回]"
    assert message["recalledAt"], "the chat bubble needs the timestamp to render 撤回"


@pytest.mark.asyncio
async def test_staff_read_only_clears_the_staff_badge(create_crud_client):
    client = create_crud_client
    conv = (
        await _post(
            client,
            "/api/dashboard/conversation/create",
            {"customerName": "郑十", "status": ConversationStatus.ACTIVE, "serviceMode": 3},
        )
    )["data"]
    # Inbound customer message → staff badge goes up (goes through the repo so
    # the unread projection is exercised, not hand-written in the test).
    from kf_agent.repositories import create_message

    async with client.test_factory() as session:
        await create_message(
            session,
            conversation_id=conv["id"],
            client_msg_id="inbound-1",
            content="在吗",
            sender_type="customer",
        )
        await session.commit()

    # Staff reply → the *customer's* badge goes up, the staff badge does not.
    await _post(
        client,
        "/api/dashboard/conversation/send_message",
        {"conversationId": conv["id"], "messageType": "text", "content": "在的"},
    )

    before = (await _get(client, f"/api/dashboard/conversation/{conv['id']}"))["data"]
    assert before["agentUnreadCount"] == 1
    assert before["customerUnreadCount"] == 1

    await _post(client, "/api/dashboard/conversation/read", {"conversationId": conv["id"]})
    after = (await _get(client, f"/api/dashboard/conversation/{conv['id']}"))["data"]
    assert after["agentUnreadCount"] == 0
    # The customer's badge is the customer's business, not the agent's.
    assert after["customerUnreadCount"] == 1


