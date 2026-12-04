"""M4 unit tests: intent two-tier, memory, context engineering."""

from __future__ import annotations

import asyncio

import pytest

from kf_agent.context import (
    append_dynamic_context,
    build_static_prefix,
    build_turn_context,
    compact_suffix,
)
from kf_agent.intent import (
    IntentClassifier,
    IntentResult,
    match_rule,
    normalize,
)
from kf_agent.memory import MemoryFact, MemoryService


class TestIntentRules:
    def test_normalize(self):
        assert normalize("  你好  ") == "你好"
        assert normalize("HELLO") == "hello"

    @pytest.mark.parametrize("text,expected", [
        ("我要转人工", "handoff_request"),
        ("我要投诉你们", "complaint"),
        ("帮我建个工单", "ticket_request"),
        ("你好", "greeting"),
        ("谢谢", "thanks"),
        ("再见", "end_conversation"),
        ("好的", "confirmation"),
    ])
    def test_strong_signals(self, text, expected):
        result = match_rule(text)
        assert result is not None
        assert result.intent == expected
        assert result.source == "rule"

    def test_no_rule_hit(self):
        assert match_rule("我充值的68块礼包没到账") is None


class TestIntentClassifier:
    @pytest.mark.asyncio
    async def test_rule_fast_path_no_llm(self, monkeypatch):
        monkeypatch.setattr("kf_agent.intent.LLMGateway.is_configured", lambda self: True)
        classifier = IntentClassifier()
        result = await classifier.classify("转人工")
        assert result.intent == "handoff_request"
        assert result.source == "rule"

    @pytest.mark.asyncio
    async def test_fallback_business_question(self, monkeypatch):
        monkeypatch.setattr("kf_agent.intent.LLMGateway.is_configured", lambda self: False)
        classifier = IntentClassifier()
        result = await classifier.classify("我充值的68块礼包没有到账")
        assert result.intent == "business_question"
        assert result.source == "fallback"
        assert result.confidence == 0.70

    @pytest.mark.asyncio
    async def test_fallback_ambiguous_short(self, monkeypatch):
        monkeypatch.setattr("kf_agent.intent.LLMGateway.is_configured", lambda self: False)
        classifier = IntentClassifier()
        result = await classifier.classify("怎么办")
        assert result.intent == "ambiguous_question"

    @pytest.mark.asyncio
    async def test_llm_classify_with_fake(self, monkeypatch):
        from unittest.mock import AsyncMock
        monkeypatch.setattr("kf_agent.intent.LLMGateway.is_configured", lambda self: True)

        class FakeGW:
            is_configured = lambda self: True
            astructured = AsyncMock(return_value=IntentResult(
                intent="emotion_escalation", confidence=0.88,
                extracted_entities={"amount": "68"}, source="llm",
            ))

        classifier = IntentClassifier(gateway=FakeGW())
        result = await classifier.classify("我很生气，充值的68块一直没到账！")
        assert result.intent == "emotion_escalation"
        assert result.source == "llm"
        assert result.extracted_entities["amount"] == "68"

    @pytest.mark.asyncio
    async def test_llm_timeout_falls_back(self, monkeypatch):
        monkeypatch.setattr("kf_agent.intent.settings.intent_llm_timeout_ms", 1)

        class SlowGW:
            is_configured = lambda self: True
            async def astructured(self, *a, **k):
                await asyncio.sleep(0.5)
                return IntentResult(intent="greeting", confidence=0.9)

        classifier = IntentClassifier(gateway=SlowGW())
        result = await classifier.classify("我要查一下订单状态是否正常")
        assert result.source == "fallback"


class TestContextEngineering:
    def test_static_prefix_stable(self):
        p1 = build_static_prefix("persona", "tools", [{"role": "user", "content": "q"}])
        p2 = build_static_prefix("persona", "tools", [{"role": "user", "content": "q"}])
        assert p1 == p2  # byte-stable

    def test_dynamic_appended_to_end(self):
        prefix = build_static_prefix("persona")
        suffix = append_dynamic_context([], intent="complaint",
                                        evidence=[{"id": "1", "text": "abc"}])
        messages = prefix + suffix + [{"role": "user", "content": "hi"}]
        # intent/evidence blocks appear after prefix, before user
        assert messages[1]["content"].startswith("[State]")
        assert messages[-2]["content"].startswith("[Knowledge evidence]")

    def test_compact_keeps_recent(self):
        suffix = [
            {"role": "system", "content": "A" * 500},
            {"role": "system", "content": "B" * 500},
            {"role": "system", "content": "C" * 100},
        ]
        result = compact_suffix(suffix, max_chars=150)
        assert len(result) < len(suffix)
        assert result[-1]["content"].startswith("C")  # most recent kept

    @pytest.mark.asyncio
    async def test_build_turn_context_no_flattening(self):
        history = [
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "first answer"},
        ]
        ctx = await build_turn_context(
            "second question", history=history, intent="business_question"
        )
        messages = ctx.to_messages()
        # History is kept as distinct messages, not flattened into user prompt
        assert {"role": "user", "content": "first question"} in messages
        assert any(m["content"] == "first answer" for m in messages)
        assert messages[-1]["content"] == "second question"
        # prefix unchanged regardless of evidence presence
        assert messages[0]["content"].startswith("You are a professional")

    @pytest.mark.asyncio
    async def test_state_note_for_complaint(self):
        from kf_agent.agent.graph import AgentGraph

        graph = AgentGraph(use_context_engine=True)
        state = graph.initial_state("投诉", evidence=[])
        state = await graph.prepare_turn(state)
        contents = [m["content"] for m in state["messages"]]
        assert any("upset" in c for c in contents)


class TestMemory:
    def test_format_for_context(self):
        facts = [
            MemoryFact(id="1", memory="客户3天前反馈过礼包未到账", score=0.9),
            MemoryFact(id="2", memory="客户偏好微信联系", score=0.8),
        ]
        text = MemoryService.format_for_context(facts)
        assert "Customer memory" in text
        assert "礼包未到账" in text
        assert "微信" in text

    def test_format_empty(self):
        assert MemoryService.format_for_context([]) == ""

    @pytest.mark.asyncio
    async def test_disabled_noop(self, monkeypatch):
        svc = MemoryService(_client=None, _enabled=False)
        assert await svc.search("q", 1) == []
        assert await svc.add([{"role": "user", "content": "x"}], 1) is False
        assert await svc.delete_all(1) is True
