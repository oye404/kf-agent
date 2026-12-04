"""Outbox 任务处理函数。

这批处理函数是 outbox 此前缺失的"最后一公里"：记录一直写得很可靠，
但没有任何消费者去处理它们，于是渠道回复永远发不出去——任务静静地堆在表里。

约定：每个处理函数接收解码后的 JSON 载荷，返回 ``True`` 表示"该标记为完成"。
返回 ``False`` 或抛异常会把记录放进退避重试队列。

**关键判断**：只有"重试之后真有可能好转"的情况才应该返回 ``False``。
``no transport configured``（渠道没配出站地址）不属于此类——配置不会自己长出来，
所以它记日志后返回 ``True``，让记录正常出队，而不是每 5 分钟重试到死信。
这条判断如果搞反，死信表会被一堆永远不会成功的任务塞满。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.channels import get_adapter
from kf_agent.models.channel import Channel

Handler = Callable[[dict[str, Any]], Awaitable[bool]]

logger = None  # 惰性替换成 structlog 句柄，见 _log()


def _log(event: str, **fields: Any) -> None:
    """惰性初始化日志器后输出一条结构化日志。"""
    global logger
    if logger is None:
        import structlog

        logger = structlog.get_logger("kf_agent.outbox")
    logger.info(event, **fields)


def _channel_config(raw: str | None) -> dict[str, Any]:
    """解析渠道的 ``config_json``，容忍空值与非法 JSON。

    渠道配置是人工在后台填的，出现半截 JSON 或类型不对都很正常。
    这里解析不出来就当空配置，让后续逻辑走"没配出站地址"的分支，
    而不是抛异常把整条记录打回重试队列。
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


async def _load_channel(
    session: AsyncSession, channel_id: int | None, provider: str
) -> Channel | None:
    """按 id 取渠道，取不到则退化为"按渠道类型取任意一条"。

    退化查找是为了兼容老数据：早期消息没有记录 channelId，
    但又必须找回凭据才能投递，只能按类型找一条可用的。
    """
    if channel_id:
        channel = await session.get(Channel, int(channel_id))
        if channel is not None:
            return channel
    result = await session.execute(
        select(Channel).where(Channel.channel_type == provider).limit(1)
    )
    return result.scalar_one_or_none()


def _outbound_target(provider: str, config: dict[str, Any]) -> str:
    """解析各厂商的出站地址，空字符串表示"没有可投递的目标"。"""
    base = str(config.get("apiBase") or "").rstrip("/")
    if provider == "telegram":
        token = str(config.get("botToken") or "")
        if not token:
            return ""
        # Telegram 的机器人令牌是拼在 URL 路径里的，这是其 API 规定的形式。
        return f"{base or 'https://api.telegram.org'}/bot{token}/sendMessage"
    if provider in ("wecom", "wechat", "wxwork_kf"):
        return str(config.get("webhookUrl") or "")
    return str(config.get("webhookUrl") or config.get("callbackUrl") or "")


def _session_factory():
    """会话工厂的间接层，让处理函数可以在没有 Postgres 的环境里被测试替换。"""
    from kf_agent.infra.db import get_session_factory

    return get_session_factory()


async def handle_channel_push(payload: dict[str, Any]) -> bool:
    """把 AI 回复投递到来源渠道。

    载荷结构：``{provider, channelId, externalUserId, text}``，
    正是 ``api/third.py`` 生成回复后入队的内容。
    """
    provider = str(payload.get("provider") or "")
    text = str(payload.get("text") or "")
    if not provider or not text.strip():
        _log("outbox.channel_push_skipped", reason="empty_payload", provider=provider)
        return True

    # 微信与企微客服用同一个适配器，其余渠道按名取。
    adapter = get_adapter("wecom" if provider in ("wechat", "wxwork_kf") else provider)
    if adapter is None:
        _log("outbox.channel_push_skipped", reason="unsupported_provider", provider=provider)
        return True

    factory = _session_factory()
    async with factory() as session:
        channel = await _load_channel(
            session, payload.get("channelId"), provider=provider
        )
        config = _channel_config(channel.config_json if channel else None)

    url = _outbound_target(provider, config)
    if not url:
        # 该渠道没有配出站地址：记录直接出队而不是重试，
        # 因为配置不会自己出现。真正的修复动作是运营去后台补配置。
        _log(
            "outbox.channel_push_skipped",
            reason="no_outbound_transport",
            provider=provider,
            channelId=payload.get("channelId"),
        )
        return True

    body = adapter.format_reply(text)
    # 不同厂商要求的会话标识字段不同：Telegram 用 chat_id，企微用 touser。
    if provider == "telegram":
        body = {
            **body,
            "chat_id": payload.get("externalUserId") or config.get("chatId"),
        }
    elif provider in ("wecom", "wechat", "wxwork_kf"):
        body = {
            **body,
            "touser": payload.get("externalUserId") or config.get("toUser"),
        }
    # 其余渠道（slack/lark/discord/zalo/email）的目标信息已包含在 URL 或
    # 既定载荷结构里，多塞一个 touser 字段会被对方接口判为非法参数直接拒绝。

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json=body)
    except httpx.HTTPError as exc:
        # 网络层故障属于"过一会儿可能就好"，重试有意义。
        _log("outbox.channel_push_failed", provider=provider, error=str(exc)[:200])
        return False  # 网络抖动：按退避重试

    if response.status_code >= 500:
        # 对方服务端错误，也可能是临时故障，继续重试。
        _log(
            "outbox.channel_push_failed",
            provider=provider,
            status=response.status_code,
            body=response.text[:200],
        )
        return False
    if response.status_code >= 400:
        # 4xx 是载荷或凭据问题，重试解决不了，直接出队并留日志给运营排查。
        _log(
            "outbox.channel_push_rejected",
            provider=provider,
            status=response.status_code,
            body=response.text[:200],
        )
        return True

    _log(
        "outbox.channel_push_delivered",
        provider=provider,
        channelId=payload.get("channelId"),
        status=response.status_code,
    )
    return True


async def handle_memory_write(payload: dict[str, Any]) -> bool:
    """把抽取出的长期事实冷写入记忆服务。

    无论写入成功与否都返回 ``True``：记忆是增强能力，
    写入失败最多是"下次问同样的问题帮不上忙"，不值得占用重试队列反复尝试。
    """
    from kf_agent.memory import MemoryService

    user_id = payload.get("userId") or payload.get("user_id")
    messages = payload.get("messages") or []
    if not user_id or not messages:
        _log("outbox.memory_write_skipped", reason="empty_payload")
        return True

    ok = await MemoryService().add(
        messages,
        user_id=int(user_id),
        run_id=payload.get("runId"),
    )
    if not ok:
        _log("outbox.memory_write_skipped", reason="memory_disabled_or_failed", userId=user_id)
    return True


async def handle_ws_notification(payload: dict[str, Any]) -> bool:
    """向看板订阅者推送实时消息。

    **已知限制**：WebSocket 连接表在进程内存里，独立部署的 worker 进程
    根本没有那些连接，所以它只能记下 ``delivered=0`` 然后出队。

    真正的推送只有在消费循环跑在 Web 进程内部时才有效
    （配置 ``KF_AGENT_OUTBOX_INLINE=1``）。要做成多进程可靠推送，
    得把这层改成 Redis 广播——接口形状不用变。
    """
    from kf_agent.api.ws import hub

    room = str(payload.get("room") or "dashboard")
    frame = payload.get("payload") or payload
    delivered = await hub.publish(room, dict(frame))
    _log("outbox.ws_notification", room=room, delivered=delivered)
    return True


def build_handlers() -> dict[str, Handler]:
    """构建"任务类型 → 处理函数"映射，供 :class:`OutboxWorker` 使用。

    ``mem0.cold_write`` 与 ``mem0_add`` 指向同一实现，是为了兼容两个版本
    入队时使用过的不同任务名，避免历史积压记录全部变成死信。
    """
    return {
        "channel.push": handle_channel_push,
        "mem0.cold_write": handle_memory_write,
        "mem0_add": handle_memory_write,
        "ws.notification": handle_ws_notification,
    }


__all__ = [
    "Handler",
    "build_handlers",
    "handle_channel_push",
    "handle_memory_write",
    "handle_ws_notification",
]
