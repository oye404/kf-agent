"""M3 unit tests: circuit breaker, output validation, agent graph, HITL."""

from __future__ import annotations

import pytest

from kf_agent.agent.circuit_breaker import (
    BreakerState,
    CircuitBreaker,
    CircuitOpenError,
)
from kf_agent.agent.graph import TERMINAL_FALLBACK, TERMINAL_HANDOFF, TERMINAL_REPLY, AgentGraph
from kf_agent.agent.hitl import HITLService
from kf_agent.agent.validation import extract_citations, validate_output


class TestCircuitBreaker:
    def test_starts_closed(self):
        cb = CircuitBreaker(failure_threshold=3)
        assert cb.state == BreakerState.CLOSED
        assert cb.allow() is True

    def test_trips_after_threshold(self):
        cb = CircuitBreaker(failure_threshold=3)
        for _ in range(3):
            cb.record_failure()
        assert cb.state == BreakerState.OPEN
        assert cb.is_open
        with pytest.raises(CircuitOpenError):
            cb.check()

    def test_success_resets(self):
        cb = CircuitBreaker(failure_threshold=2)
        cb.record_failure()
        cb.record_success()
        assert cb.state == BreakerState.CLOSED
        assert cb.failure_count == 0

    def test_half_open_after_timeout(self):
        cb = CircuitBreaker(failure_threshold=2, reset_timeout_s=0)
        cb.record_failure()
        cb.record_failure()
        assert cb.state == BreakerState.OPEN
        assert cb.allow() is True  # transitions to HALF_OPEN
        assert cb.state == BreakerState.HALF_OPEN
        assert cb.allow() is False  # only one trial
        cb.record_success()
        assert cb.state == BreakerState.CLOSED

    def test_half_open_failure_reopens(self):
        cb = CircuitBreaker(failure_threshold=1, reset_timeout_s=0)
        cb.record_failure()
        cb.allow()
        cb.record_failure()
        assert cb.state == BreakerState.OPEN


class TestValidation:
    def test_extract_citations(self):
        reply = "See [KB-123] and [知识:456] and [ref:abc]."
        cites = extract_citations(reply)
        assert set(cites) == {"123", "456", "abc"}

    def test_valid_citations(self):
        result = validate_output("Answer [KB-123]", ["123"])
        assert result.valid is True

    def test_citation_hallucination_veto(self):
        result = validate_output("Answer [KB-999]", ["123"])
        assert result.valid is False
        assert result.reason == "citation_hallucination"
        assert result.invalid_citations == ["999"]

    def test_no_evidence_requires_fallback(self):
        result = validate_output("The package arrives in 2 days", [], knowledge_required=True)
        assert result.valid is False
        assert result.requires_fallback is True

    def test_no_citation_is_ok_when_evidence_exists(self):
        result = validate_output("General answer without citation", ["123"], knowledge_required=True)
        assert result.valid is True


class TestAgentGraph:
    @pytest.fixture(autouse=True)
    def _no_real_llm(self, monkeypatch):
        """Keep graph tests deterministic — fake clients drive the LLM path explicitly."""
        from kf_agent.config import settings as s
        monkeypatch.setattr(s, "openai_api_key", None)
        monkeypatch.setattr(s, "openai_api_base", None)

    def make_graph(self):
        return AgentGraph()

    @pytest.mark.asyncio
    async def test_normal_reply_with_evidence(self):
        graph = self.make_graph()
        state = graph.initial_state(
            "我的礼包没到账",
            evidence=[{"id": "KB-1", "text": "礼包通常24小时内到账", "score": 0.9}],
        )
        final, events = await graph.run(state)
        assert final["terminal_action"] == TERMINAL_REPLY
        assert any(e.startswith("data:") for e in events)
        assert any('"type": "done"' in e for e in events)

    @pytest.mark.asyncio
    async def test_hallucination_triggers_fallback(self):
        # Inject a fake gateway that fabricates an invalid citation
        class FakeResponse:
            class Choice:
                class Message:
                    content = "到账时间是3天 [KB-999]"
                message = Message()
                finish_reason = "stop"
            choices = [Choice()]
            usage = type("U", (), {"prompt_tokens": 10, "completion_tokens": 5})()
            _hidden_params = {"response_cost": 0.001}

        class FakeClient:
            async def acompletion(self, **kwargs):
                return FakeResponse()

        # Patch is_configured True so graph uses LLM path
        from kf_agent.llm import LLMGateway

        gw = LLMGateway(client=FakeClient())
        gw.is_configured = lambda: True  # type: ignore
        graph = AgentGraph(gateway=gw)
        state = graph.initial_state(
            "礼包到账?", evidence=[{"id": "KB-1", "text": "24小时", "score": 0.9}]
        )
        final, events = await graph.run(state)
        assert final["terminal_action"] == TERMINAL_FALLBACK
        assert final["validation_reason"] == "citation_hallucination"

    @pytest.mark.asyncio
    async def test_no_evidence_offers_handoff(self):
        graph = self.make_graph()
        state = graph.initial_state("礼包没到账", evidence=[])
        final, events = await graph.run(state)
        # Mock reply mentions human agent; no evidence -> no knowledge_required -> reply OK
        assert final["terminal_action"] in (TERMINAL_REPLY, TERMINAL_FALLBACK)
        assert "human" in final["reply_text"].lower()

    @pytest.mark.asyncio
    async def test_explicit_handoff_signal(self):
        class FakeResponse:
            class Choice:
                class Message:
                    content = "HANDOFF: customer demands refund"
                message = Message()
                finish_reason = "stop"
            choices = [Choice()]
            usage = type("U", (), {"prompt_tokens": 5, "completion_tokens": 5})()
            _hidden_params = {"response_cost": 0.001}

        class FakeClient:
            async def acompletion(self, **kwargs):
                return FakeResponse()

        from kf_agent.llm import LLMGateway

        gw = LLMGateway(client=FakeClient())
        gw.is_configured = lambda: True  # type: ignore
        graph = AgentGraph(gateway=gw)
        state = graph.initial_state("退款", evidence=[])
        final, events = await graph.run(state)
        assert final["terminal_action"] == TERMINAL_HANDOFF
        assert "refund" in final["handoff_reason"]

    @pytest.mark.asyncio
    async def test_circuit_open_triggers_handoff(self):
        from kf_agent.agent.circuit_breaker import BreakerState, CircuitBreaker

        graph = self.make_graph()
        state = graph.initial_state("hi")
        state["llm_breaker"] = CircuitBreaker(state=BreakerState.OPEN, reset_timeout_s=999)
        final, events = await graph.run(state)
        assert final["terminal_action"] == TERMINAL_HANDOFF
        assert final["handoff_reason"] == "circuit_breaker_open"

    @pytest.mark.asyncio
    async def test_prepare_turn_publishes_intent_and_evidence_to_the_trace(self, monkeypatch):
        """The trace must record what the model was handed, not just the reply."""
        from kf_agent.agent import graph as graph_module

        captured: list[dict] = []
        monkeypatch.setattr(
            graph_module, "update_current_trace", lambda **kw: captured.append(kw["metadata"])
        )

        graph = self.make_graph()
        state = graph.initial_state(
            "我的礼包没到账",
            evidence=[
                {"id": "KB-1", "text": "礼包24小时内到账", "score": 0.91},
                {"id": "KB-2", "text": "可联系客服", "score": 0.55},
            ],
        )
        state["intent"] = "business_question"
        state["intent_confidence"] = 0.87

        prepared = await graph.prepare_turn(state)

        assert prepared["messages"]
        assert captured, "prepare_turn should publish trace metadata"
        meta = captured[-1]
        assert meta["intent"] == "business_question"
        assert meta["intentConfidence"] == 0.87
        assert meta["evidenceIds"] == ["KB-1", "KB-2"]
        assert meta["evidenceCount"] == 2
        assert meta["systemPromptVersion"] == "builtin"

    @pytest.mark.asyncio
    async def test_managed_prompt_replaces_the_system_prompt(self, monkeypatch):
        from kf_agent.infra import prompts as prompts_mod
        from kf_agent.infra.prompts import ManagedPrompt

        managed = ManagedPrompt(
            name="kf-agent-system",
            version=2,
            label="production",
            text="MANAGED PERSONA: be brief.",
            raw=object(),
        )
        monkeypatch.setattr(prompts_mod, "configure_from_settings", lambda: managed)

        graph = self.make_graph()
        prepared = await graph.prepare_turn(graph.initial_state("你好"))

        assert prepared["system_prompt"].startswith("MANAGED PERSONA")
        assert prepared["langfuse_prompt"] is managed.raw
        assert prepared["system_prompt_version"] == "kf-agent-system@2"

    @pytest.mark.asyncio
    async def test_generation_links_prompt_without_leaking_to_litellm(self):
        from kf_agent.llm import LLMGateway

        captured: dict = {}

        class FakeResponse:
            class Choice:
                class Message:
                    content = "ok"
                message = Message()
                finish_reason = "stop"
            choices = [Choice()]
            usage = type("U", (), {"prompt_tokens": 1, "completion_tokens": 1})()

        class FakeClient:
            async def acompletion(self, **kwargs):
                captured.update(kwargs)
                return FakeResponse()

        gateway = LLMGateway(client=FakeClient())
        sentinel = object()
        response = await gateway.acomplete(
            [{"role": "user", "content": "hi"}], prompt=sentinel
        )

        assert response.content == "ok"
        assert "prompt" not in captured  # SDK-only argument, never sent to LiteLLM


class TestHITL:
    @pytest.mark.asyncio
    async def test_create_and_resume_checkpoint(self, db_session):
        service = HITLService(db_session)
        cp = await service.create_checkpoint(
            conversation_id=1,
            agent_run_id=None,
            source_message_id=10,
            tool_name="process_refund",
            tool_args={"order_id": "ORD123", "token": "secret123"},
        )
        assert cp.checkpoint_id.startswith("cp-")
        assert "secret123" not in cp.prompt_text  # PII/secret not leaked

        pending = await service.get_pending(1)
        assert pending is not None

        result = await service.resume(1, approved=True, reason="confirmed by user")
        assert result is not None
        assert result["approved"] is True
        assert result["tool_name"] == "process_refund"

        # No more pending
        assert await service.get_pending(1) is None

    def test_parse_confirmation_bilingual(self):
        assert HITLService.parse_confirmation("确认") is True
        assert HITLService.parse_confirmation("yes") is True
        assert HITLService.parse_confirmation("取消") is False
        assert HITLService.parse_confirmation("no") is False
        assert HITLService.parse_confirmation("也许吧") is None

    @pytest.mark.asyncio
    async def test_resume_none_when_no_checkpoint(self, db_session):
        service = HITLService(db_session)
        result = await service.resume(999, approved=True)
        assert result is None
