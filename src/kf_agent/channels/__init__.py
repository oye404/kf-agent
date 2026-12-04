"""渠道 webhook 适配层（里程碑 M6）。

职责是把企业微信 / Telegram / Slack / 飞书 / Discord / Zalo / 邮件这些外部渠道
的各异报文，统一归一化成 ``InboundMessage``，并负责校验 webhook 签名，
随后交给消息发送主流程处理。上层业务因此只需面对一种入站结构。

设计约束：适配器必须"无状态且不抛错"。``parse`` 对不认识的事件返回 None 表示
静默忽略（多数平台会重推、还会发 ack 事件），而不是抛异常——一个未处理的
事件类型不该让 webhook 返回 500 从而触发平台无限重试。
"""

from __future__ import annotations

import hashlib
import hmac
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class InboundMessage:
    """归一化后的入站消息。

    ``channel_message_id`` 是渠道侧的消息标识，用于对抗重复推送（幂等去重），
    缺失时下游会退化为按内容判重。
    """

    channel: str
    external_user_id: str
    content: str
    channel_message_id: str
    extra: dict[str, Any] | None = None


class ChannelAdapter(ABC):
    """渠道适配器抽象基类：校验、解析、回包三件事。"""

    channel_name: str = ""

    @abstractmethod
    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        """校验 webhook 的真实性。"""
        ...

    @abstractmethod
    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        """把渠道原始报文解析成归一化消息；返回 None 表示忽略（如 ack 事件）。"""
        ...

    @abstractmethod
    def format_reply(self, text: str) -> dict[str, Any]:
        """按本渠道的出站协议格式封装一条回复。"""
        ...


class WeComAdapter(ChannelAdapter):
    """企业微信客服 webhook。"""

    channel_name = "wecom"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        # 企业微信用 msg_signature = sha1(排序后的 token/timestamp/nonce 拼接)。
        # 这里是简化实现：只做签名比对，未解密消息体；完整的 AES 解码交给官方 SDK。
        msg_sig = headers.get("msg_signature", "")
        timestamp = headers.get("timestamp", "")
        nonce = headers.get("nonce", "")
        if not all([msg_sig, timestamp, nonce]):
            return False
        parts = sorted([secret, timestamp, nonce])
        raw = "".join(parts).encode("utf-8")
        expected = hashlib.sha1(raw).hexdigest()
        return hmac.compare_digest(msg_sig, expected)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        if payload.get("msgtype") != "text":
            return None  # 忽略非文本与 ack 事件
        sender = payload.get("from", {})
        text = payload.get("text", {}).get("content", "")
        if not text:
            return None
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str(sender.get("userid", sender.get("id", ""))),
            content=text,
            channel_message_id=str(payload.get("msgid", "")),
            extra={"chatid": payload.get("chatid")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"msgtype": "text", "text": {"content": text}}


class TelegramAdapter(ChannelAdapter):
    channel_name = "telegram"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        # Telegram 用切换 webhook 时登记的 secret_token 头做校验，无需签名计算。
        token = headers.get("x-telegram-bot-api-secret-token", "")
        return hmac.compare_digest(token, secret)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        # 非消息更新（编辑、回调查询等）没有 message 字段或没有文本，一律忽略。
        msg = payload.get("message")
        if not msg or "text" not in msg:
            return None
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str(msg.get("from", {}).get("id", "")),
            content=msg.get("text", ""),
            channel_message_id=str(msg.get("message_id", "")),
            extra={"chat_id": msg.get("chat", {}).get("id")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"text": text, "parse_mode": "HTML"}


class SlackAdapter(ChannelAdapter):
    """Slack Events API 的消息事件。"""

    channel_name = "slack"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        # Slack 对 ``v0:<timestamp>:<body>`` 做 HMAC-SHA256 签名。
        timestamp = headers.get("x-slack-request-timestamp", "")
        signature = headers.get("x-slack-signature", "")
        if not secret or not timestamp or not signature:
            return False
        base = b"v0:" + timestamp.encode("utf-8") + b":" + body
        expected = "v0=" + hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature, expected)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        # 首次配置回调地址时 Slack 会发 url_verification 挑战，不是客户消息。
        if payload.get("type") == "url_verification":
            return None
        event = payload.get("event") or {}
        # 带 subtype 的是编辑/删除等变体事件，带 bot_id 的是机器人发言，
        # 两者都必须过滤，否则机器人会和自己在同一会话里对话。
        if event.get("type") != "message" or event.get("subtype") or event.get("bot_id"):
            return None
        text = str(event.get("text") or "")
        if not text:
            return None
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str(event.get("user") or ""),
            content=text,
            channel_message_id=str(event.get("ts") or ""),
            extra={"channel": event.get("channel"), "thread_ts": event.get("thread_ts")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"text": text}


class LarkAdapter(ChannelAdapter):
    """飞书/Lark 事件订阅（``im.message.receive_v1``）。"""

    channel_name = "lark"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        header_signature = headers.get("x-lark-signature", "")
        timestamp = headers.get("x-lark-request-timestamp", "")
        nonce = headers.get("x-lark-request-nonce", "")
        if not secret or not header_signature:
            return False
        raw = (timestamp + nonce + secret).encode("utf-8") + body
        expected = hashlib.sha256(raw).hexdigest()
        return hmac.compare_digest(header_signature, expected)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        event = payload.get("event") or {}
        message = event.get("message") or {}
        if message.get("message_type") not in (None, "text"):
            return None
        # 飞书把正文塞在 JSON 字符串里（``{"text": "..."}``），解析失败则原样当文本用。
        content = message.get("content") or "{}"
        try:
            import json

            text = str(json.loads(content).get("text") or "")
        except (TypeError, ValueError):
            text = str(content)
        if not text:
            return None
        sender = event.get("sender") or {}
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str((sender.get("sender_id") or {}).get("open_id") or ""),
            content=text,
            channel_message_id=str(message.get("message_id") or ""),
            extra={"chat_id": message.get("chat_id")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"msg_type": "text", "content": {"text": text}}


class DiscordAdapter(ChannelAdapter):
    """Discord webhook / 机器人消息事件。"""

    channel_name = "discord"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        # 官方校验用 Ed25519 + 应用公钥，此处不实现；无法配置公钥的部署
        # 退而使用自定义共享头密钥。未配置密钥时直接放行（开发环境）。
        provided = headers.get("x-webhook-secret", "")
        if not secret:
            return True
        return hmac.compare_digest(provided, secret)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        author = payload.get("author") or {}
        # 过滤机器人自身的发言，避免自问自答死循环。
        if author.get("bot"):
            return None
        text = str(payload.get("content") or "")
        if not text:
            return None
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str(author.get("id") or ""),
            content=text,
            channel_message_id=str(payload.get("id") or ""),
            extra={"channel_id": payload.get("channel_id")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"content": text}


class ZaloAdapter(ChannelAdapter):
    """Zalo 官方账号（OA）webhook。"""

    channel_name = "zalo"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        mac = headers.get("x-zevent-signature", "")
        if not secret:
            return True
        expected = "mac=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(mac, expected)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        # Zalo 会推送大量事件类型，只关心用户发文本这一种。
        if payload.get("event_name") not in (None, "user_send_text"):
            return None
        message = payload.get("message") or {}
        text = str(message.get("text") or "")
        if not text:
            return None
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str((payload.get("sender") or {}).get("id") or ""),
            content=text,
            channel_message_id=str(message.get("msg_id") or ""),
            extra={"oa_id": (payload.get("recipient") or {}).get("id")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"message": {"text": text}}


class EmailAdapter(ChannelAdapter):
    """邮件转工单网关：入站邮件已由邮件中继解析成 JSON。"""

    channel_name = "email"

    def verify(self, headers: dict[str, str], body: bytes, secret: str) -> bool:
        if not secret:
            return True
        provided = headers.get("x-webhook-secret", "")
        return hmac.compare_digest(provided, secret)

    def parse(self, payload: dict[str, Any]) -> InboundMessage | None:
        # 发件人字段在不同中继实现里形态不一：字符串、``{"email": ...}``、
        # ``{"address": ...}`` 都出现过，逐个兼容。
        sender = payload.get("from") or payload.get("sender") or ""
        if isinstance(sender, dict):
            sender = sender.get("email") or sender.get("address") or ""
        text = str(payload.get("text") or payload.get("body") or "")
        if not text:
            return None
        return InboundMessage(
            channel=self.channel_name,
            external_user_id=str(sender),
            content=text,
            channel_message_id=str(payload.get("messageId") or payload.get("id") or ""),
            extra={"subject": payload.get("subject", "")},
        )

    def format_reply(self, text: str) -> dict[str, Any]:
        return {"text": text}


#: 渠道名到单例适配器的注册表。适配器无状态，进程内复用即可。
_ADAPTERS: dict[str, ChannelAdapter] = {
    "wecom": WeComAdapter(),
    "telegram": TelegramAdapter(),
    "slack": SlackAdapter(),
    "lark": LarkAdapter(),
    "discord": DiscordAdapter(),
    "zalo": ZaloAdapter(),
    "email": EmailAdapter(),
}


def get_adapter(channel: str) -> ChannelAdapter | None:
    """按渠道名取适配器；未接入的渠道返回 None，由调用方决定报错方式。"""
    return _ADAPTERS.get(channel)
