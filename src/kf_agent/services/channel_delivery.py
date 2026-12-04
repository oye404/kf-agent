"""把坐席发出的消息回送到客户所在的外部渠道。

引入本模块之前，``conversation/send_message`` 只往库里插一行记录：访客端
（Web/控件）靠 websocket 的 ``message.created`` 事件能收到，但企业微信、
Telegram 这类 webhook 渠道的客户收不到人工回复——因为 webhook 路径上
没有任何地方为 ``channel.push`` 写入 outbox 记录。

设计要点：投递一律走 outbox（事务性发件箱），而不是在这里直接调渠道 API。
这样渠道故障不会拖垮发消息接口，重试与限流交由 outbox worker 统一处理。
Web/控件类渠道不需要 outbox 记录，websocket 推送已经覆盖。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.channel import Channel
from kf_agent.models.conversation import Conversation
from kf_agent.models.customer import Customer
from kf_agent.outbox import OutboxMessage, OutboxWriter

#: 由内嵌控件 / Web 客户端直接渲染的渠道类型，无需 outbox 投递。
INLINE_CHANNEL_TYPES = {"", "web", "widget", "webchat", "h5"}

#: 出站处理器与适配器期望的别名映射：把入库时使用的渠道类型规整成投递侧的 provider 名。
PROVIDER_ALIASES = {
    "wechat": "wechat",
    "wxwork_kf": "wecom",
    "wecom_kf": "wecom",
}


def provider_for(channel_type: str) -> str:
    """把渠道类型转换为投递 provider 名；没有别名时原样返回。"""
    value = (channel_type or "").strip().lower()
    return PROVIDER_ALIASES.get(value, value)


def is_inline_channel(channel_type: str) -> bool:
    """判断是否为前端直连渲染的渠道（这类渠道不写 outbox）。"""
    return (channel_type or "").strip().lower() in INLINE_CHANNEL_TYPES


async def enqueue_channel_push(
    session: AsyncSession,
    *,
    conversation: Conversation | None,
    text: str,
    channel: Channel | None = None,
    payload_extra: dict[str, Any] | None = None,
) -> bool:
    """把一条出站消息排进投递队列；写入 outbox 记录时返回 True。

    以下情况直接返回 False、不写记录：没有会话、正文为空、渠道缺失或属于
    内联渲染渠道。这些都是"不需要外部投递"，而不是错误。

    未知 provider 仍会入队：投递侧会以 ``unsupported_provider`` 记一条日志并消费掉
    该记录。这样新增渠道类型时问题会显式出现在日志里，而不是在这里被静默吞掉、
    事后无迹可查。
    """
    if conversation is None or not (text or "").strip():
        return False
    if channel is None and conversation.channel_id:
        channel = await session.get(Channel, conversation.channel_id)
    if channel is None or is_inline_channel(channel.channel_type):
        return False

    # 外部渠道投递需要客户在该渠道的标识；取不到就留空，交由渠道侧报错暴露配置问题。
    external_user_id = ""
    if conversation.customer_id:
        customer = await session.get(Customer, conversation.customer_id)
        if customer is not None:
            external_user_id = customer.external_id or ""

    await OutboxWriter(session).enqueue(
        OutboxMessage(
            task_type="channel.push",
            payload={
                "provider": provider_for(channel.channel_type),
                "channelId": channel.id,
                "externalUserId": external_user_id,
                "conversationId": conversation.id,
                "text": text,
                **(payload_extra or {}),
            },
            # 聚合 id 让同一会话的投递消息在 outbox 里可被成组定位与按序处理。
            aggregate_id=f"conversation:{conversation.id}",
        )
    )
    return True


__all__ = ["enqueue_channel_push", "is_inline_channel", "provider_for"]
