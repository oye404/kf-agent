"""M25: WebSocket cross-instance fanout (P1-8)."""

from __future__ import annotations

import asyncio
import json

import pytest

from kf_agent.api.ws import ConnectionHub, redis_fanout_loop


class FakeSocket:
    def __init__(self):
        self.sent: list[dict] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


@pytest.mark.asyncio
async def test_local_publish_reaches_room(monkeypatch):
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "ws_redis_enabled", False, raising=False)
    hub = ConnectionHub()
    ws = FakeSocket()
    await hub.join("notification", ws)

    assert await hub.publish("notification", {"type": "hi"}) == 1
    assert ws.sent == [{"type": "hi"}]
    # Another room must not receive it.
    other = FakeSocket()
    await hub.join("dashboard", other)
    await hub.publish("notification", {"type": "again"})
    assert other.sent == []


@pytest.mark.asyncio
async def test_redis_failure_falls_back_to_local(monkeypatch):
    import kf_agent.infra.redis as redis_module
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "ws_redis_enabled", True, raising=False)

    def broken_redis():
        raise ConnectionError("redis down")

    monkeypatch.setattr(redis_module, "get_redis", broken_redis)
    hub = ConnectionHub()
    ws = FakeSocket()
    await hub.join("dashboard", ws)

    assert await hub.publish("dashboard", {"type": "fallback"}) == 1
    assert ws.sent == [{"type": "fallback"}]


@pytest.mark.asyncio
async def test_redis_publish_used_when_enabled(monkeypatch):
    import kf_agent.infra.redis as redis_module
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "ws_redis_enabled", True, raising=False)
    published: list[tuple[str, str]] = []

    class FakeRedis:
        async def publish(self, channel, frame):
            published.append((channel, frame))
            return 1

    monkeypatch.setattr(redis_module, "get_redis", lambda: FakeRedis())
    hub = ConnectionHub()
    ws = FakeSocket()
    await hub.join("dashboard", ws)

    assert await hub.publish("dashboard", {"type": "remote"}) == 1
    # Redis path does not double-deliver locally; the subscriber does that.
    assert ws.sent == []
    channel, frame = published[0]
    assert channel == settings.ws_redis_channel
    assert json.loads(frame) == {"room": "dashboard", "payload": {"type": "remote"}}


@pytest.mark.asyncio
async def test_fanout_loop_is_noop_when_disabled(monkeypatch):
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "ws_redis_enabled", False, raising=False)
    stop = asyncio.Event()
    await asyncio.wait_for(redis_fanout_loop(stop), timeout=1)
