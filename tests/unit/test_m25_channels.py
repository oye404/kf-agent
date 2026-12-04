"""M25: new channel adapters — Slack, Lark, Discord, Zalo, email."""

from __future__ import annotations

import hashlib
import hmac
import json

from kf_agent.channels import get_adapter


class TestSlack:
    def test_parse_message_event(self):
        inbound = get_adapter("slack").parse(
            {
                "type": "event_callback",
                "event": {"type": "message", "user": "U1", "text": "礼包没到账", "ts": "1.1"},
            }
        )
        assert inbound is not None
        assert inbound.external_user_id == "U1"
        assert inbound.content == "礼包没到账"
        assert inbound.channel_message_id == "1.1"

    def test_ignores_bots_and_edits(self):
        adapter = get_adapter("slack")
        assert adapter.parse({"event": {"type": "message", "bot_id": "B1", "text": "x"}}) is None
        assert adapter.parse({"event": {"type": "message", "subtype": "edited", "text": "x"}}) is None
        assert adapter.parse({"type": "url_verification"}) is None

    def test_signature(self):
        secret = "s3cr3t"
        body = b'{"type":"event_callback"}'
        signature = "v0=" + hmac.new(
            secret.encode(), b"v0:1700000000:" + body, hashlib.sha256
        ).hexdigest()
        headers = {"x-slack-request-timestamp": "1700000000", "x-slack-signature": signature}
        adapter = get_adapter("slack")
        assert adapter.verify(headers, body, secret) is True
        assert adapter.verify(headers, body + b" ", secret) is False

    def test_format_reply(self):
        assert get_adapter("slack").format_reply("hi") == {"text": "hi"}


class TestLark:
    def test_parse_text_message(self):
        payload = {
            "event": {
                "sender": {"sender_id": {"open_id": "ou_1"}},
                "message": {
                    "message_type": "text",
                    "content": json.dumps({"text": "退款怎么申请"}),
                    "message_id": "om_1",
                    "chat_id": "oc_1",
                },
            }
        }
        inbound = get_adapter("lark").parse(payload)
        assert inbound is not None
        assert inbound.external_user_id == "ou_1"
        assert inbound.content == "退款怎么申请"

    def test_signature(self):
        secret, ts, nonce = "lark-secret", "1700000000", "n1"
        body = b'{"type":"event"}'
        expected = hashlib.sha256((ts + nonce + secret).encode() + body).hexdigest()
        headers = {
            "x-lark-signature": expected,
            "x-lark-request-timestamp": ts,
            "x-lark-request-nonce": nonce,
        }
        assert get_adapter("lark").verify(headers, body, secret) is True
        assert get_adapter("lark").verify(headers, body, "other") is False

    def test_format_reply(self):
        assert get_adapter("lark").format_reply("hi") == {
            "msg_type": "text",
            "content": {"text": "hi"},
        }


class TestDiscord:
    def test_parse(self):
        inbound = get_adapter("discord").parse(
            {"id": "m1", "content": "怎么退款", "author": {"id": "u1"}, "channel_id": "c1"}
        )
        assert inbound is not None
        assert inbound.content == "怎么退款"

    def test_ignores_bot(self):
        assert get_adapter("discord").parse(
            {"content": "x", "author": {"id": "u1", "bot": True}}
        ) is None

    def test_verify(self):
        adapter = get_adapter("discord")
        assert adapter.verify({"x-webhook-secret": "k"}, b"", "k") is True
        assert adapter.verify({"x-webhook-secret": "bad"}, b"", "k") is False
        assert adapter.format_reply("hi") == {"content": "hi"}


class TestZalo:
    def test_parse(self):
        inbound = get_adapter("zalo").parse(
            {
                "event_name": "user_send_text",
                "sender": {"id": "z1"},
                "message": {"text": "发票怎么开", "msg_id": "zm1"},
            }
        )
        assert inbound is not None
        assert inbound.content == "发票怎么开"

    def test_verify(self):
        secret = "zalo"
        mac = "mac=" + hmac.new(secret.encode(), b"{}", hashlib.sha256).hexdigest()
        assert get_adapter("zalo").verify({"x-zevent-signature": mac}, b"{}", secret) is True
        assert get_adapter("zalo").format_reply("hi") == {"message": {"text": "hi"}}


class TestEmail:
    def test_parse_from_dict(self):
        inbound = get_adapter("email").parse(
            {"from": {"email": "a@b.com"}, "subject": "退款", "text": "我要退款", "id": "1"}
        )
        assert inbound is not None
        assert inbound.external_user_id == "a@b.com"
        assert inbound.extra["subject"] == "退款"

    def test_parse_from_string(self):
        inbound = get_adapter("email").parse({"from": "a@b.com", "body": "你好"})
        assert inbound is not None and inbound.content == "你好"

    def test_verify(self):
        adapter = get_adapter("email")
        assert adapter.verify({"x-webhook-secret": "k"}, b"", "k") is True
        assert adapter.verify({}, b"", "k") is False


def test_all_providers_registered():
    for name in ("wecom", "telegram", "slack", "lark", "discord", "zalo", "email"):
        assert get_adapter(name) is not None
    assert get_adapter("wechat_official") is None
