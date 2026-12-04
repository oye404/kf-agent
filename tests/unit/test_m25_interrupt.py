"""M25: turn cancellation (P1-7) — a human takeover stops the bot mid-answer."""

from __future__ import annotations

import pytest

from kf_agent.agent.graph import TERMINAL_INTERRUPTED, AgentGraph
from kf_agent.agent.turn_registry import TurnRegistry, turns


class CountingGateway:
    """Gateway whose first completion cancels the turn, like a real takeover."""

    def __init__(self) -> None:
        self.calls = 0
        self.on_call = None

    def is_configured(self) -> bool:
        return True

    async def acomplete(self, messages, tools=None):  # noqa: ANN001, ARG002
        self.calls += 1
        if self.on_call is not None:
            self.on_call()
        raise AssertionError("LLM must not be called after a successful cancel gate")


@pytest.mark.asyncio
async def test_registry_cancel_releases_token():
    registry = TurnRegistry()
    token = await registry.begin(1, 10)
    assert registry.active(1) is token
    assert token.check() is False

    assert await registry.cancel(1, "human_takeover") is True
    assert token.cancelled is True
    assert token.reason == "human_takeover"
    assert token.check() is True
    # Cancel marks the token; the owner removes it when the turn unwinds.
    assert registry.active(1) is token

    await registry.finish(token)
    assert registry.active(1) is None


@pytest.mark.asyncio
async def test_registry_second_turn_cancels_first():
    registry = TurnRegistry()
    first = await registry.begin(2, 20)
    second = await registry.begin(2, 21)
    assert first.cancelled is True
    assert second.cancelled is False
    assert registry.active(2) is second


@pytest.mark.asyncio
async def test_cancel_unknown_conversation_is_noop():
    registry = TurnRegistry()
    assert await registry.cancel(99, "x") is False


@pytest.mark.asyncio
async def test_graph_stops_before_first_llm_call_when_cancelled():
    gateway = CountingGateway()
    graph = AgentGraph(use_context_engine=False)
    graph.gateway = gateway  # type: ignore[assignment]
    state = graph.initial_state("你好")
    final, events = await graph.run(state, cancelled=lambda: True)

    assert gateway.calls == 0
    assert final["terminal_action"] == TERMINAL_INTERRUPTED
    assert final["reply_text"] == ""
    assert any('"interrupted": true' in event for event in events)


class MockGateway:
    """Deterministic gateway so the test never reaches a real provider."""

    def is_configured(self) -> bool:
        return False


@pytest.mark.asyncio
async def test_graph_runs_normally_without_cancellation():
    graph = AgentGraph(use_context_engine=False)
    graph.gateway = MockGateway()  # type: ignore[assignment]
    state = graph.initial_state("我的礼包没到账", evidence=[{"id": "KB-1", "text": "24小时到账"}])
    final, events = await graph.run(state, cancelled=lambda: False)
    assert final["terminal_action"] != TERMINAL_INTERRUPTED
    assert final["reply_text"]


def test_module_registry_is_shared():
    from kf_agent.agent.turn_registry import TurnRegistry as ImportedRegistry

    assert isinstance(turns, ImportedRegistry)
