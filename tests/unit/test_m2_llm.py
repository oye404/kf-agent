"""M2 unit tests: LLM gateway, SSE protocol, message idempotency."""

from __future__ import annotations

import json

import pytest

from kf_agent.llm import LLMGateway, LLMUsage, estimate_cost, resolve_model
from kf_agent.llm.events import SSEEvent, sse_done, sse_error, sse_format
from kf_agent.services import build_messages, stream_ai_reply


class TestLLMGateway:
    @pytest.fixture(autouse=True)
    def _isolate_llm_settings(self, monkeypatch):
        """LLM unit tests assume no proxy/default-model config (deterministic)."""
        from kf_agent import llm as llm_mod
        monkeypatch.setattr(llm_mod.settings, "openai_api_base", None)
        monkeypatch.setattr(llm_mod.settings, "default_model", "gpt-4o-mini")

    def test_resolve_model_default(self):
        assert resolve_model(None) == "gpt-4o-mini"

    def test_resolve_model_override(self):
        assert resolve_model("qwen-plus") == "qwen-plus"

    def test_estimate_cost_known_model(self):
        cost = estimate_cost("gpt-4o-mini", 1_000_000, 1_000_000)
        assert cost == pytest.approx(0.75)

    def test_estimate_cost_unknown_model(self):
        assert estimate_cost("unknown-model", 1000, 1000) == 0.0

    def test_usage_accumulate(self):
        a = LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.01)
        b = LLMUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30, cost_usd=0.02)
        a.accumulate(b)
        assert a.prompt_tokens == 30
        assert a.completion_tokens == 15
        assert a.cost_usd == pytest.approx(0.03)

    @pytest.mark.asyncio
    async def test_acomplete_with_fake_client(self):
        class FakeChoice:
            class Message:
                content = "Hello world"
            message = Message()
            finish_reason = "stop"

        class FakeResponse:
            choices = [FakeChoice()]
            usage = type("U", (), {"prompt_tokens": 10, "completion_tokens": 3})()
            _hidden_params = {"response_cost": 0.001}

        class FakeClient:
            async def acompletion(self, **kwargs):
                assert kwargs["model"] == "gpt-4o-mini"
                assert kwargs["messages"][0]["role"] == "system"
                return FakeResponse()

        gw = LLMGateway(client=FakeClient())
        resp = await gw.acomplete([{"role": "system", "content": "hi"}])
        assert resp.content == "Hello world"
        assert resp.usage.prompt_tokens == 10
        assert resp.usage.cost_usd == pytest.approx(0.001)

    @pytest.mark.asyncio
    async def test_astream_with_fake_client(self):
        class Chunk:
            class Choice:
                class Delta:
                    content = "tok"
                delta = Delta()
            choices = [Choice()]

        class FakeResponse:
            def __aiter__(self):
                async def gen():
                    for _ in range(3):
                        yield Chunk()
                return gen()

        class FakeClient:
            async def acompletion(self, **kwargs):
                assert kwargs["stream"] is True
                return FakeResponse()

        gw = LLMGateway(client=FakeClient())
        tokens = [t async for t in gw.astream([{"role": "user", "content": "hi"}])]
        assert tokens == ["tok", "tok", "tok"]

    @pytest.mark.asyncio
    async def test_astructured_with_fake_client(self):
        from pydantic import BaseModel

        class Intent(BaseModel):
            intent: str
            confidence: float

        class FakeChoice:
            message = type("M", (), {"content": '{"intent":"greeting","confidence":0.9}'})()
        class FakeResponse:
            choices = [FakeChoice()]

        class FakeClient:
            async def acompletion(self, **kwargs):
                assert kwargs["response_format"] is Intent
                return FakeResponse()

        gw = LLMGateway(client=FakeClient())
        result = await gw.astructured([{"role": "user", "content": "hi"}], Intent)
        assert result.intent == "greeting"
        assert result.confidence == pytest.approx(0.9)


class TestSSEProtocol:
    def test_sse_format(self):
        frame = sse_format(SSEEvent.TOKEN, {"content": "你好"})
        assert frame.startswith("data: ")
        assert frame.endswith("\n\n")
        payload = json.loads(frame[6:].strip())
        assert payload["type"] == "token"
        assert payload["content"] == "你好"

    def test_sse_error(self):
        frame = sse_error(300500, "AI unavailable")
        payload = json.loads(frame[6:].strip())
        assert payload["type"] == "error"
        assert payload["code"] == 300500

    def test_sse_done(self):
        frame = sse_done(42, text="bye")
        payload = json.loads(frame[6:].strip())
        assert payload["type"] == "done"
        assert payload["message_id"] == 42
        assert payload["text"] == "bye"


class TestMessageAssembly:
    def test_build_messages_without_conversation(self):
        msgs = build_messages(None, "我要查订单")
        assert msgs[0]["role"] == "system"
        assert msgs[-1] == {"role": "user", "content": "我要查订单"}
        assert len(msgs) == 2

    def test_build_messages_with_conversation(self):
        conv = type(
            "C", (), {"last_message_summary": "customer asked about order"}
        )()
        msgs = build_messages(conv, "还没到账")
        assert len(msgs) == 3
        assert "order" in msgs[1]["content"]

    @pytest.mark.asyncio
    async def test_mock_stream_when_no_key(self, monkeypatch):
        # Force gateway.is_configured() to False
        monkeypatch.setattr("kf_agent.services.gateway.is_configured", lambda: False)
        events = [e async for e in stream_ai_reply("我的礼包没到账")]
        assert len(events) >= 2
        payloads = [json.loads(e[6:].strip()) for e in events]
        assert all(p["type"] in ("token", "done") for p in payloads)
        assert payloads[-1]["type"] == "done"
        assert payloads[-1]["mock"] is True
        assert "礼包没到账" in payloads[-1]["text"]
