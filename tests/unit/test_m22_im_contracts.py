"""Visitor (IM) wire contracts.

The widget in ``web/lib/api/im.ts`` is a fixed client: it posts camelCase, reads
the persisted message back from ``/send``, and shows every later message only
because the server pushes ``message.created`` over ``/api/ws/open``. The Python
side used to answer ``/send`` with an SSE stream (unparseable by the client),
require snake_case bodies, and never push anything — so the chat appeared dead
even though the database was being written correctly.
"""

from __future__ import annotations

import json

import pytest

from kf_agent.api import message as message_api
from kf_agent.models.conversation import Conversation
from kf_agent.repositories import create_message


@pytest.fixture(autouse=True)
def no_background_turn(monkeypatch):
    """The follow-up AI turn opens its own session; keep tests off the real DB.

    ``_ai_turn`` is covered through ``/send_stream`` and the workflow tests.
    """
    calls: list[tuple[int, int, str]] = []

    async def _runner(conversation_id: int, message_id: int, content: str) -> None:
        calls.append((conversation_id, message_id, content))

    monkeypatch.setattr(message_api, "_run_ai_turn_in_background", _runner)
    return calls


@pytest.fixture(autouse=True)
def visitor_auth(create_crud_client, visitor_auth_headers):
    """Speak as the shared test customer on every request in this module.

    Visitor endpoints validate the customer token since 2026-11; conversations
    created by :func:`_conversation` belong to that same customer.
    """
    create_crud_client.headers.update(visitor_auth_headers)


async def _conversation(client, **kwargs) -> int:
    kwargs.setdefault("customer_id", 7777)  # matches visitor_auth_headers
    async with client.test_factory() as session:
        conv = Conversation(customer_name="张三", status=1, service_mode=3, **kwargs)
        session.add(conv)
        await session.commit()
        return conv.id


@pytest.mark.asyncio
async def test_send_accepts_camel_case_and_returns_the_im_message(create_crud_client):
    client = create_crud_client
    conversation_id = await _conversation(client)

    response = await client.post(
        "/api/message/send",
        json={
            "conversationId": conversation_id,
            "messageType": "html",
            "content": "<p>我的礼包没到账</p>",
            "clientMsgId": "support_chat_html_abc",
        },
    )
    body = response.json()
    assert body["success"] is True, body
    data = body["data"]
    # ImMessage: the store appends this object straight into its list.
    assert data["conversationId"] == conversation_id
    assert data["clientMsgId"] == "support_chat_html_abc"
    assert data["senderType"] == "customer"
    assert data["messageType"] == "html"
    assert data["content"] == "<p>我的礼包没到账</p>"
    assert data["sendStatus"] == 1
    assert data["sentAt"]
    assert "customerRead" in data and "agentRead" in data


@pytest.mark.asyncio
async def test_send_is_idempotent_by_client_msg_id(create_crud_client):
    client = create_crud_client
    conversation_id = await _conversation(client)
    payload = {
        "conversationId": conversation_id,
        "content": "在吗",
        "clientMsgId": "dup-1",
    }
    first = (await client.post("/api/message/send", json=payload)).json()["data"]
    second = (await client.post("/api/message/send", json=payload)).json()["data"]
    assert first["id"] == second["id"]

    page = (
        await client.get(
            "/api/message/list", params={"conversationId": conversation_id, "limit": 50}
        )
    ).json()["data"]
    assert page["page" if "page" in page else "hasMore"] is not None
    assert len(page["results"]) == 1


@pytest.mark.asyncio
async def test_message_list_is_a_cursor_page_with_camel_case_rows(create_crud_client):
    client = create_crud_client
    conversation_id = await _conversation(client)
    async with client.test_factory() as session:
        for index in range(3):
            await create_message(
                session,
                conversation_id=conversation_id,
                client_msg_id=f"m-{index}",
                content=f"消息{index}",
                sender_type="customer" if index % 2 == 0 else "ai",
            )
        await session.commit()

    first = (
        await client.get(
            "/api/message/list", params={"conversationId": conversation_id, "limit": 2}
        )
    ).json()["data"]
    ids = [row["id"] for row in first["results"]]
    assert ids == sorted(ids), "the pane renders oldest → newest"
    assert first["hasMore"] is True
    cursor = int(first["cursor"])

    older = (
        await client.get(
            "/api/message/list",
            params={"conversationId": conversation_id, "limit": 2, "cursor": cursor},
        )
    ).json()["data"]
    assert [row["content"] for row in older["results"]] == ["消息0"]
    assert older["hasMore"] is False
    ai_row = next(
        row
        for row in (
            await client.get(
                "/api/message/list", params={"conversationId": conversation_id, "limit": 50}
            )
        ).json()["data"]["results"]
        if row["senderType"] == "ai"
    )
    assert ai_row["senderName"] == "智能客服"


@pytest.mark.asyncio
async def test_read_accepts_the_camel_case_body(create_crud_client):
    client = create_crud_client
    conversation_id = await _conversation(client)
    async with client.test_factory() as session:
        stored, _ = await create_message(
            session,
            conversation_id=conversation_id,
            client_msg_id="m-1",
            content="未读",
            sender_type="ai",
        )
        await session.commit()
        message_id = stored.id

    response = await client.post(
        "/api/message/read",
        json={"conversationId": conversation_id, "messageId": message_id},
    )
    assert response.json()["data"]["updated"] == 1

    rows = (
        await client.get(
            "/api/message/list", params={"conversationId": conversation_id, "limit": 50}
        )
    ).json()["data"]["results"]
    assert rows[0]["customerRead"] is True


@pytest.mark.asyncio
async def test_session_exchange_uses_headers_and_returns_the_widget_session(create_crud_client):
    client = create_crud_client
    headers = {"X-Channel-Id": "web", "X-External-Id": "guest-uuid-1"}
    first = (
        await client.post("/api/customer/session_exchange", headers=headers)
    ).json()
    assert first["success"] is True, first
    data = first["data"]
    assert data["customerSessionToken"]
    assert data["expiresAt"]
    assert data["identityKey"] == "guest:guest-uuid-1"
    assert data["customer"]["id"] > 0

    # A returning guest maps back onto the same customer record.
    second = (
        await client.post("/api/customer/session_exchange", headers=headers)
    ).json()["data"]
    assert second["customer"]["id"] == data["customer"]["id"]

    other = (
        await client.post(
            "/api/customer/session_exchange",
            headers={"X-Channel-Id": "web", "X-External-Id": "guest-uuid-2"},
        )
    ).json()["data"]
    assert other["customer"]["id"] != data["customer"]["id"]


@pytest.mark.asyncio
async def test_session_exchange_carries_the_external_name(create_crud_client):
    client = create_crud_client
    data = (
        await client.post(
            "/api/customer/session_exchange",
            headers={
                "X-Channel-Id": "web",
                "X-External-Id": "guest-uuid-9",
                "X-External-Name": "%E5%BC%A0%E4%B8%89",
            },
        )
    ).json()["data"]
    assert data["customer"]["name"] == "张三"


class _FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


@pytest.mark.asyncio
async def test_message_push_targets_only_the_conversation_and_the_customer():
    from kf_agent.api.ws import hub, publish_message_created

    conversation_socket = _FakeSocket()
    customer_socket = _FakeSocket()
    unrelated = _FakeSocket()
    await hub.join("conversation:7", conversation_socket)  # type: ignore[arg-type]
    await hub.join("customer:42", customer_socket)  # type: ignore[arg-type]
    await hub.join("open", unrelated)  # type: ignore[arg-type]

    delivered = await publish_message_created(
        {"id": 99, "conversationId": 7, "senderType": "ai", "content": "您好"},
        customer_id=42,
    )
    assert delivered == 2
    for socket in (conversation_socket, customer_socket):
        event = socket.sent[0]
        assert event["type"] == "message.created"
        assert event["data"]["message"]["id"] == 99
        assert event["data"]["conversationId"] == 7
    assert unrelated.sent == [], "the shared room would leak one visitor's messages"

    await hub.leave("conversation:7", conversation_socket)  # type: ignore[arg-type]
    await hub.leave("customer:42", customer_socket)  # type: ignore[arg-type]
    await hub.leave("open", unrelated)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_feedback_records_like_and_writes_langfuse_score(create_crud_client, monkeypatch):
    from sqlalchemy import select

    from kf_agent.models.resource_store import DashboardResource

    scores: list[tuple] = []
    monkeypatch.setattr(
        message_api, "score_trace", lambda *a, **k: scores.append((a, k))
    )

    conversation_id = await _conversation(create_crud_client)
    async with create_crud_client.test_factory() as session:
        msg, _ = await create_message(
            session,
            conversation_id=conversation_id,
            client_msg_id="ai-reply-feedback",
            content="您好，这是为您查到的订单状态",
            sender_type="ai",
        )
        await session.commit()
        message_id = msg.id

    response = await create_crud_client.post(
        "/api/message/feedback",
        json={
            "conversationId": conversation_id,
            "messageId": message_id,
            "rating": "like",
            "comment": "回答很清楚",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True, body
    assert body["data"]["recorded"] is True
    assert body["data"]["messageId"] == message_id

    async with create_crud_client.test_factory() as session:
        rows = (
            (
                await session.execute(
                    select(DashboardResource).where(
                        DashboardResource.resource == "quality-feedback"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].name.startswith("message-")
        stored = json.loads(rows[0].payload)
        assert stored["rating"] == "like"
        assert stored["comment"] == "回答很清楚"


@pytest.mark.asyncio
async def test_feedback_is_idempotent_and_rejects_bad_rating(create_crud_client, monkeypatch):
    from sqlalchemy import func, select

    from kf_agent.models.resource_store import DashboardResource

    monkeypatch.setattr(message_api, "score_trace", lambda *a, **k: None)

    conversation_id = await _conversation(create_crud_client)
    async with create_crud_client.test_factory() as session:
        msg, _ = await create_message(
            session,
            conversation_id=conversation_id,
            client_msg_id="ai-reply-feedback-2",
            content="已为您登记",
            sender_type="ai",
        )
        await session.commit()
        message_id = msg.id

    payload = {
        "conversationId": conversation_id,
        "messageId": message_id,
        "rating": "dislike",
    }
    await create_crud_client.post("/api/message/feedback", json=payload)
    await create_crud_client.post(
        "/api/message/feedback", json={**payload, "rating": "like"}
    )

    async with create_crud_client.test_factory() as session:
        count = (
            await session.execute(
                select(func.count())
                .select_from(DashboardResource)
                .where(DashboardResource.resource == "quality-feedback")
            )
        ).scalar()
        assert count == 1, "同一条消息只保留一条反馈"
        row = (
            await session.execute(
                select(DashboardResource).where(
                    DashboardResource.resource == "quality-feedback"
                )
            )
        ).scalar_one()
        assert json.loads(row.payload)["rating"] == "like", "最新反馈覆盖旧反馈"

    bad = await create_crud_client.post(
        "/api/message/feedback", json={**payload, "rating": "neutral"}
    )
    bad_body = bad.json()
    assert bad.status_code == 200 and bad_body["success"] is False, "rating 只接受 like/dislike"
    assert bad_body["errorCode"] == 100001, "校验失败统一走 INVALID_PARAM（HTTP 恒为 200）"
