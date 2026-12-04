"""M6 unit tests: outbox, gray bucketing, channel webhooks."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from kf_agent.channels import get_adapter
from kf_agent.outbox import (
    OutboxMessage,
    OutboxWorker,
    OutboxWriter,
    is_rollout_eligible,
    sha256_bucket,
)


class TestOutbox:
    @pytest.mark.asyncio
    async def test_enqueue_and_drain(self, db_session):
        writer = OutboxWriter(db_session)
        msg = await writer.enqueue(OutboxMessage(
            task_type="mem0_add", payload={"user_id": 1}, aggregate_id="msg-1"
        ))
        assert msg.status == 0

        processed = []
        async def handler(payload):
            processed.append(payload)
            return True

        worker = OutboxWorker({"mem0_add": handler})
        count = await worker.drain_once(db_session)
        assert count == 1
        assert processed == [{"user_id": 1}]
        assert msg.status == 2  # done

    @pytest.mark.asyncio
    async def test_retry_on_failure(self, db_session):
        writer = OutboxWriter(db_session)
        msg = await writer.enqueue(OutboxMessage(task_type="flaky", payload={}))

        attempts = []
        async def flaky(payload):
            attempts.append(1)
            return len(attempts) > 1  # fail first (1>1 False), succeed second (2>1 True)

        worker = OutboxWorker({"flaky": flaky})
        await worker.drain_once(db_session)
        assert msg.status == 1  # retry
        assert msg.attempts == 1
        # Simulate backoff elapsed: reset available_at to now, then second drain succeeds
        msg.available_at = datetime.now(UTC)
        await worker.drain_once(db_session)
        assert msg.status == 2  # done on second attempt
        assert msg.attempts == 1  # attempts counts failures only

    @pytest.mark.asyncio
    async def test_dead_letter_after_max_attempts(self, db_session):
        writer = OutboxWriter(db_session)
        msg = await writer.enqueue(OutboxMessage(task_type="broken", payload={}, max_attempts=2))

        async def broken(payload):
            return False

        worker = OutboxWorker({"broken": broken})
        for _ in range(2):
            msg.available_at = datetime.now(UTC)  # skip backoff in test
            await worker.drain_once(db_session)
        assert msg.status == 3  # dead
        assert msg.attempts == 2


class TestRollout:
    def test_stable_bucket(self):
        b1 = sha256_bucket("conv:42:agent:1")
        b2 = sha256_bucket("conv:42:agent:1")
        assert b1 == b2

    def test_rollout_boundaries(self):
        key = "conv:1:agent:1"
        assert is_rollout_eligible(key, 0) is False
        assert is_rollout_eligible(key, 100) is True

    def test_rollout_distribution(self):
        eligible = sum(is_rollout_eligible(f"conv:{i}", 50) for i in range(1000))
        assert 400 < eligible < 600  # roughly 50%


class TestChannels:
    def test_wecom_parse_text(self):
        adapter = get_adapter("wecom")
        msg = adapter.parse({
            "msgtype": "text", "from": {"userid": "u123"},
            "text": {"content": "礼包没到账"}, "msgid": "m1",
        })
        assert msg is not None
        assert msg.external_user_id == "u123"
        assert msg.content == "礼包没到账"
        assert msg.channel == "wecom"

    def test_wecom_ignore_non_text(self):
        adapter = get_adapter("wecom")
        assert adapter.parse({"msgtype": "image"}) is None

    def test_telegram_parse(self):
        adapter = get_adapter("telegram")
        msg = adapter.parse({
            "message": {
                "message_id": 5,
                "from": {"id": 999},
                "text": "hi",
                "chat": {"id": 888},
            }
        })
        assert msg is not None
        assert msg.external_user_id == "999"
        assert msg.content == "hi"

    def test_telegram_verify(self):
        adapter = get_adapter("telegram")
        assert adapter.verify({"x-telegram-bot-api-secret-token": "secret"}, b"", "secret") is True
        assert adapter.verify({"x-telegram-bot-api-secret-token": "wrong"}, b"", "secret") is False

    def test_format_reply(self):
        assert get_adapter("wecom").format_reply("hello")["msgtype"] == "text"
        assert "text" in get_adapter("telegram").format_reply("hello")
