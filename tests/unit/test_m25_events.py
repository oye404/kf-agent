"""M25: event log + notifications (P1-1) and memory cold-writes (P1-2)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from kf_agent.models.conversation import Conversation, ConversationEventLog
from kf_agent.outbox import OutboxRecord
from kf_agent.services.events import (
    create_notification,
    notification_payload,
    notify_conversation_assignee,
    notify_user,
    record_event,
    safe_record_event,
    unread_count,
)
from kf_agent.services.memory_writes import enqueue_memory_cold_write


class TestEventLog:
    @pytest.mark.asyncio
    async def test_record_event_persists_payload(self, db_session):
        row = await record_event(
            db_session,
            conversation_id=7,
            event_type="assigned",
            operator_type="user",
            operator_id=3,
            content="客服小王接管",
            payload={"assigneeId": 3},
        )
        assert row.id
        stored = await db_session.get(ConversationEventLog, row.id)
        assert stored.event_type == "assigned"
        assert stored.operator_id == 3
        assert json.loads(stored.payload) == {"assigneeId": 3}

    @pytest.mark.asyncio
    async def test_safe_record_event_swallows_failure(self, db_session, monkeypatch):
        async def boom(*args, **kwargs):
            raise RuntimeError("db down")

        monkeypatch.setattr("kf_agent.services.events.record_event", boom)
        assert await safe_record_event(db_session, conversation_id=1, event_type="x") is None


class TestNotifications:
    @pytest.mark.asyncio
    async def test_create_notification_writes_store_and_outbox(self, db_session):
        row = await create_notification(
            db_session,
            user_id=5,
            title="你有新的会话",
            content="客户张三",
            notification_type="conversation",
            biz_type="conversation",
            biz_id=12,
            action_url="/dashboard/conversations?id=12",
        )
        assert row.resource == "notification"
        payload = json.loads(row.payload)
        assert payload["recipientUserId"] == 5
        assert payload["readAt"] is None
        assert payload["actionUrl"].endswith("id=12")

        outbox = (await db_session.execute(select(OutboxRecord))).scalars().all()
        assert any(r.task_type == "ws.notification" for r in outbox)
        frame = json.loads(next(r.payload for r in outbox if r.task_type == "ws.notification"))
        assert frame["room"] == "notification"
        assert frame["payload"]["data"]["id"] == row.id

    @pytest.mark.asyncio
    async def test_notify_user_skips_zero(self, db_session):
        assert await notify_user(db_session, user_id=0, title="x") is None
        assert await notify_user(db_session, user_id=8, title="x") is not None

    @pytest.mark.asyncio
    async def test_notify_assignee_reads_conversation(self, db_session):
        conv = Conversation(customer_name="张三", current_assignee_id=6)
        db_session.add(conv)
        await db_session.flush()

        row = await notify_conversation_assignee(db_session, conv.id, title="新会话")
        assert row is not None
        payload = json.loads(row.payload)
        assert payload["recipientUserId"] == 6
        assert payload["bizId"] == conv.id

        conv.current_assignee_id = None
        assert await notify_conversation_assignee(db_session, conv.id, title="新会话") is None

    @pytest.mark.asyncio
    async def test_unread_count_scoped_to_recipient(self, db_session):
        await create_notification(db_session, user_id=1, title="a", push=False)
        await create_notification(db_session, user_id=2, title="b", push=False)
        await create_notification(db_session, user_id=0, title="broadcast", push=False)
        # User 1 sees their own plus the broadcast row.
        assert await unread_count(db_session, 1) == 2
        assert await unread_count(db_session, 2) == 2
        assert await unread_count(db_session) == 3

    def test_payload_contract(self):
        payload = notification_payload(user_id=3, title="t", content="c")
        for key in (
            "recipientUserId",
            "title",
            "content",
            "notificationType",
            "bizType",
            "bizId",
            "actionUrl",
            "readAt",
            "createdAt",
        ):
            assert key in payload


class TestMemoryWrites:
    @pytest.mark.asyncio
    async def test_enqueues_cold_write(self, db_session):
        await enqueue_memory_cold_write(
            db_session, user_id=4, user_content="礼包没到账", reply_text="已为您登记"
        )
        row = (
            await db_session.execute(
                select(OutboxRecord).where(OutboxRecord.task_type == "mem0.cold_write")
            )
        ).scalar_one()
        payload = json.loads(row.payload)
        assert payload["userId"] == 4
        assert [m["role"] for m in payload["messages"]] == ["user", "assistant"]

    @pytest.mark.asyncio
    async def test_skips_empty_reply_or_anonymous(self, db_session):
        await enqueue_memory_cold_write(db_session, user_id=4, user_content="x", reply_text="")
        await enqueue_memory_cold_write(db_session, user_id=0, user_content="x", reply_text="y")
        rows = (await db_session.execute(select(OutboxRecord))).scalars().all()
        assert rows == []
