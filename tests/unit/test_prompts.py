"""Prompt management: resolve a Langfuse prompt by label with safe fallbacks."""

from __future__ import annotations

import pytest

from kf_agent.infra import observability as obs
from kf_agent.infra import prompts


class FakePrompt:
    def __init__(self, payload, version=3, config=None, tags=None):
        self.prompt = payload
        self.version = version
        self.config = config or {}
        self.tags = tags or []

    def compile(self, **variables):
        if isinstance(self.prompt, str):
            return self.prompt.format(**variables)
        return [
            {**message, "content": (message.get("content") or "").format(**variables)}
            for message in self.prompt
        ]


class FakePromptsAPI:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls: list[dict] = []

    def get_prompt(self, name, **kwargs):
        self.calls.append({"name": name, **kwargs})
        if self.error:
            raise self.error
        return self.result


class FakeSDK:
    def __init__(self, result=None, error=None):
        self.prompts = FakePromptsAPI(result, error)

    def get_prompt(self, name, **kwargs):
        return self.prompts.get_prompt(name, **kwargs)


@pytest.fixture
def sdk(monkeypatch):
    def install(result=None, error=None):
        client = FakeSDK(result, error)
        monkeypatch.setattr(obs, "_client", client)
        monkeypatch.setattr(obs, "_initialized", True)
        return client

    return install


def test_resolves_text_prompt_by_label(sdk):
    client = sdk(FakePrompt("You are {role}.", version=4, config={"temperature": 0}))

    resolved = prompts.get_prompt("kf-agent-system", label="production")

    assert resolved is not None
    assert (resolved.name, resolved.version, resolved.label) == ("kf-agent-system", 4, "production")
    assert resolved.text == "You are {role}."
    assert resolved.config == {"temperature": 0}
    call = client.prompts.calls[0]
    assert call["label"] == "production"
    assert call["version"] is None


def test_explicit_version_does_not_send_label(sdk):
    client = sdk(FakePrompt("v1 text", version=1))

    resolved = prompts.get_prompt("kf-agent-system", version=1)

    assert resolved is not None and resolved.version == 1
    assert client.prompts.calls[0]["label"] is None
    assert client.prompts.calls[0]["version"] == 1


def test_missing_prompt_degrades_to_none(sdk):
    sdk(error=RuntimeError("Prompt not found"))

    assert prompts.get_prompt("kf-agent-system", label="production") is None


def test_disabled_observability_skips_the_call(monkeypatch):
    monkeypatch.setattr(obs, "_client", None)
    monkeypatch.setattr(obs, "_initialized", False)

    assert prompts.get_prompt("kf-agent-system") is None


def test_chat_prompt_is_flattened_into_roles(sdk):
    sdk(
        FakePrompt(
            [
                {"role": "system", "content": "You are {role}."},
                {"role": "user", "content": "{{question}}"},
            ]
        )
    )

    resolved = prompts.get_prompt("kf-agent-chat", label="production")

    assert resolved is not None
    assert resolved.text.startswith("[system] You are {role}.")
    assert "[user]" in resolved.text


def test_settings_opt_in(monkeypatch, sdk):
    from kf_agent.config import settings

    sdk(FakePrompt("managed text", version=2))
    monkeypatch.setattr(settings, "langfuse_prompt_name", "")
    assert prompts.configure_from_settings() is None

    monkeypatch.setattr(settings, "langfuse_prompt_name", "kf-agent-system")
    monkeypatch.setattr(settings, "langfuse_prompt_label", "production")
    resolved = prompts.configure_from_settings()
    assert resolved is not None and resolved.text == "managed text"
