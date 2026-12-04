"""Observability: traces/spans are recorded when Langfuse is enabled and are a
transparent passthrough when it is not."""

from __future__ import annotations

import asyncio
import os
from contextlib import contextmanager

import pytest

from kf_agent.infra import observability as obs


class FakeObservation:
    def __init__(self, name: str, **kwargs):
        self.id = f"obs-{name}"
        self.name = name
        self.kwargs = kwargs
        self.updates: list[dict] = []
        self.children: list[FakeObservation] = []

    def update(self, **kwargs) -> None:
        self.updates.append(kwargs)


class FakeGeneration(FakeObservation):
    pass


class FakeSpan(FakeObservation):
    pass


class FakeObservationContext:
    """Mimics ``start_as_current_observation`` nested through a context stack."""

    def __init__(self, client: FakeClient, as_type: str, name: str, kwargs: dict):
        self.client = client
        self.as_type = as_type
        self.name = name
        self.kwargs = kwargs

    def __enter__(self) -> FakeObservation:
        observation: FakeObservation
        if self.as_type == "generation":
            observation = FakeGeneration(self.name, **self.kwargs)
        else:
            observation = FakeSpan(self.name, **self.kwargs)
        if self.client.stack:
            self.client.stack[-1].children.append(observation)
        else:
            self.client.roots.append(observation)
        self.client.stack.append(observation)
        return observation

    def __exit__(self, *exc_info) -> bool:
        self.client.stack.pop()
        return False


class FakeClient:
    def __init__(self):
        self.roots: list[FakeObservation] = []
        self.stack: list[FakeObservation] = []
        self.attributes: list[dict] = []
        self.scores: list[dict] = []
        self.flushed = False

    def start_as_current_observation(self, *, as_type: str = "span", name: str, **kwargs):
        return FakeObservationContext(self, as_type, name, kwargs)

    def get_current_trace_id(self) -> str:
        return "trace-1"

    def create_score(self, **kwargs) -> None:
        self.scores.append(kwargs)

    def flush(self) -> None:
        self.flushed = True

    def shutdown(self) -> None:
        self.flushed = True


@pytest.fixture
def langfuse(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(obs, "_client", client)
    monkeypatch.setattr(obs, "_initialized", True)

    @contextmanager
    def fake_propagate(**kwargs):
        client.attributes.append(kwargs)
        yield

    monkeypatch.setattr(obs, "propagate_attributes", fake_propagate)
    yield client


def test_disabled_observability_is_a_noop(monkeypatch):
    monkeypatch.setattr(obs, "_client", None)
    monkeypatch.setattr(obs, "_initialized", False)

    async def scenario():
        with obs.trace_scope("agent_turn", input={"message": "hi"}) as trace:
            assert trace is None
            with obs.span_scope("agent.llm") as span:
                assert span is None
                with obs.generation_scope("llm", model="gpt-4o-mini") as generation:
                    assert generation is None

        @obs.observe(name="node")
        async def node():
            return {"reply_text": "ok"}

        assert await node() == {"reply_text": "ok"}

    asyncio.run(scenario())
    assert obs.is_enabled() is False


@pytest.mark.asyncio
async def test_turn_trace_contains_nested_spans_and_generations(langfuse):
    seen_generations: list[FakeGeneration] = []

    @obs.observe(name="agent.llm")
    async def node():
        with obs.generation_scope("llm", model="gpt-4o-mini", input=[{"role": "user"}]) as generation:
            seen_generations.append(generation)
            obs.end_generation(
                generation,
                output="您好",
                usage={"input": 3, "output": 2, "total": 5, "unit": "TOKENS"},
            )
        return {"reply_text": "您好", "terminal_action": "reply"}

    @obs.traced_turn(
        "agent_turn",
        metadata_from=lambda args: {"conversationId": args.get("conversation_id")},
    )
    async def turn(user_content: str, conversation_id: int = 0, outcome: dict | None = None):
        result = await node()
        if outcome is not None:
            outcome.update(
                {
                    "reply_text": result["reply_text"],
                    "terminal_action": "reply",
                    "status": "succeeded",
                    "intent": "greeting",
                }
            )
        yield "chunk-1"
        yield "chunk-2"

    outcome: dict = {}
    chunks = [chunk async for chunk in turn("你好", conversation_id=7, outcome=outcome)]
    assert chunks == ["chunk-1", "chunk-2"]
    assert outcome["langfuse_trace_id"] == "trace-1"

    # Trace-level attributes (session/user/tags/name) come from propagate_attributes.
    attributes = langfuse.attributes[0]
    assert attributes["session_id"] == "conversation:7"
    assert attributes["trace_name"] == "agent_turn"
    assert attributes["tags"] == ["kf-agent"]
    assert attributes["metadata"] == {"conversationId": 7}

    root = langfuse.roots[0]
    assert root.name == "agent_turn"
    assert root.kwargs["input"] == {"message": "你好"}
    assert root.kwargs["metadata"] == {"conversationId": 7}
    assert root.updates[-1]["output"]["status"] == "succeeded"
    assert root.updates[-1]["output"]["reply"] == "您好"

    assert len(root.children) == 1
    span = root.children[0]
    assert span.name == "agent.llm"
    assert span.updates[-1]["output"]["terminal_action"] == "reply"

    assert len(span.children) == 1
    generation = span.children[0]
    assert isinstance(generation, FakeGeneration)
    assert seen_generations[0] is generation
    assert generation.kwargs["model"] == "gpt-4o-mini"
    assert generation.updates[-1]["output"] == "您好"
    assert generation.updates[-1]["usage_details"] == {"input": 3, "output": 2, "total": 5}


@pytest.mark.asyncio
async def test_turn_trace_records_errors_and_span_failures(langfuse):
    @obs.observe(name="agent.tools")
    async def fail():
        raise RuntimeError("tool exploded")

    @obs.traced_turn("agent_turn")
    async def turn(user_content: str, outcome: dict | None = None):
        await fail()
        yield "never"  # pragma: no cover

    with pytest.raises(RuntimeError):
        async for _ in turn("hi"):
            pass

    root = langfuse.roots[0]
    assert "error" in root.updates[-1]["metadata"]
    assert root.children[0].updates[-1]["level"] == "ERROR"


def test_usage_details_accepts_legacy_and_otel_keys():
    assert obs._usage_details({"input": 3, "output": 2, "total": 5, "unit": "TOKENS"}) == {
        "input": 3,
        "output": 2,
        "total": 5,
    }
    assert obs._usage_details({"prompt_tokens": 4, "completion_tokens": 1}) == {
        "input": 4,
        "output": 1,
    }
    assert obs._usage_details(None) is None


def test_usage_details_excludes_cost_from_token_counts():
    """费用是美元，绝不能混进 token 的 usage_details。"""
    assert obs._usage_details({"input": 3, "total": 5, "cost": 0.0012}) == {
        "input": 3,
        "total": 5,
    }


def test_cost_details_maps_dollars_separately():
    assert obs._cost_details({"input": 3, "total": 5, "cost": 0.0012}) == {
        "input": 0.0012,
        "total": 0.0012,
    }
    assert obs._cost_details({"input": 3, "total": 5}) is None
    assert obs._cost_details({"cost": 0}) is None
    assert obs._cost_details(None) is None


@pytest.mark.asyncio
async def test_end_generation_writes_cost_details(langfuse):
    with obs.trace_scope("agent_turn"):
        with obs.generation_scope("llm", model="gpt-4o-mini") as generation:
            obs.end_generation(
                generation,
                output="您好",
                usage={"input": 3, "total": 5, "cost": 0.0009},
            )

    generation = langfuse.roots[0].children[0]
    assert generation.updates[-1]["cost_details"] == {"input": 0.0009, "total": 0.0009}
    assert generation.updates[-1]["usage_details"] == {"input": 3, "total": 5}


def test_sample_by_trace_id_is_deterministic_and_bounded():
    assert obs._sample_by_trace_id("t", 1.0) is True
    assert obs._sample_by_trace_id("t", 0.0) is False
    # 同一个 trace id 多次调用结果一致（整条链路一起采/一起丢）。
    assert all(
        obs._sample_by_trace_id("trace-stable", 0.5)
        == obs._sample_by_trace_id("trace-stable", 0.5)
        for _ in range(20)
    )


def test_force_keep_trace_marks_failed_traces(monkeypatch):
    monkeypatch.setattr(obs, "_forced_trace_ids", set())
    obs.force_keep_trace("failed-trace")
    with obs._forced_ids_lock:
        assert "failed-trace" in obs._forced_trace_ids


def test_local_controller_bypasses_the_system_proxy(monkeypatch):
    monkeypatch.setattr(obs.settings, "langfuse_host", "http://localhost:3001")
    monkeypatch.setattr(obs.urllib.request, "getproxies", lambda: {})
    monkeypatch.setenv("NO_PROXY", "example.com")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)

    assert obs.bypass_proxy_for_local_controller() is True
    bypass = os.environ["NO_PROXY"].split(",")
    assert "example.com" in bypass
    assert {"localhost", "127.0.0.1", "::1"} <= set(bypass)
    assert os.environ["no_proxy"] == os.environ["NO_PROXY"]


def test_remote_controller_keeps_the_proxy_settings(monkeypatch):
    monkeypatch.setattr(obs.settings, "langfuse_host", "https://cloud.langfuse.com")
    monkeypatch.setenv("NO_PROXY", "example.com")

    assert obs.bypass_proxy_for_local_controller() is False
    assert os.environ["NO_PROXY"] == "example.com"


@pytest.mark.asyncio
async def test_generation_scope_links_a_prompt_version(langfuse):
    sentinel = object()

    with obs.trace_scope("agent_turn"):
        with obs.generation_scope("llm", model="qwen3.5-plus", prompt=sentinel) as generation:
            obs.end_generation(generation, output="ok")

    generation = langfuse.roots[0].children[0]
    assert generation.kwargs["prompt"] is sentinel


@pytest.mark.asyncio
async def test_generation_scope_omits_prompt_when_unset(langfuse):
    with obs.trace_scope("agent_turn"):
        with obs.generation_scope("llm", model="qwen3.5-plus"):
            pass

    assert "prompt" not in langfuse.roots[0].children[0].kwargs


def test_update_current_trace_merges_metadata_across_calls(langfuse):
    """prepare_turn must add keys without dropping the turn's identifiers."""
    with obs.trace_scope("agent_turn", metadata={"conversationId": 3}):
        obs.update_current_trace(metadata={"intent": "refund"})
        obs.update_current_trace(metadata={"evidenceIds": ["KB-1"], "evidenceCount": 1})

    assert langfuse.roots[0].updates[-1]["metadata"] == {
        "conversationId": 3,
        "intent": "refund",
        "evidenceIds": ["KB-1"],
        "evidenceCount": 1,
    }


def test_update_current_trace_keeps_output_when_only_metadata_is_sent(langfuse):
    with obs.trace_scope("agent_turn"):
        obs.update_current_trace(metadata={"evidenceCount": 0})

    payload = langfuse.roots[0].updates[-1]
    assert payload["metadata"] == {"evidenceCount": 0}
    assert "output" not in payload


def test_current_trace_id_is_empty_when_tracing_is_disabled(monkeypatch):
    monkeypatch.setattr(obs, "_client", None)
    monkeypatch.setattr(obs, "_initialized", False)

    assert obs.current_trace_id() == ""
    obs.score_trace("trace-1", "kf.citation_valid", 1.0)  # must not raise


def test_score_trace_writes_a_numeric_score(langfuse):
    obs.score_trace("trace-1", "kf.citation_valid", 0.0, comment="invalid citation")

    assert langfuse.scores == [
        {
            "trace_id": "trace-1",
            "name": "kf.citation_valid",
            "value": 0.0,
            "comment": "invalid citation",
            "data_type": "NUMERIC",
        }
    ]
