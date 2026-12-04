"""消息仓储：幂等落库（对应里程碑 M2）。

幂等键用客户端消息 id（需求 P-16）：重复提交返回已存在的那条，
而不是再插一条。这个能力支撑三个真实场景——访客连点两次发送、
网络超时前端重试、渠道 webhook 重复推送。少了它，客户会看到自己的话被重复两遍。

AI 回复的幂等键是 ``ai_reply_{source_id}``，含义是"针对这条客户消息只允许有一条
AI 回复"，避免重试流程产出两条回答。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.message import Message


async def get_by_client_msg_id(
    session: AsyncSession, conversation_id: int, client_msg_id: str
) -> Message | None:
    """按（会话, 客户端消息 id）查已存在的消息。"""
    result = await session.execute(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_msg_id == client_msg_id,
        )
    )
    return result.scalar_one_or_none()


async def create_message(
    session: AsyncSession,
    *,
    conversation_id: int,
    client_msg_id: str,
    content: str,
    sender_type: str = "customer",
    sender_id: int = 0,
    message_type: str = "text",
    payload: str = "{}",
    request_id: str = "",
    workflow_run_id: int | None = None,
) -> tuple[Message, bool]:
    """幂等地创建消息，返回（消息, 是否新建）。

    若同（会话, 客户端消息 id）已存在，直接返回旧记录且 ``created=False``，
    不产生任何写入。
    """
    existing = await get_by_client_msg_id(session, conversation_id, client_msg_id)
    if existing:
        return existing, False

    now = datetime.now(UTC)
    msg = Message(
        conversation_id=conversation_id,
        client_msg_id=client_msg_id,
        request_id=request_id,
        content=content,
        sender_type=sender_type,
        sender_id=sender_id,
        message_type=message_type,
        payload=payload,
        send_status=1,
        sent_at=now,
        workflow_run_id=workflow_run_id,
    )
    session.add(msg)
    await session.flush()

    # 同步会话行上的冗余投影。
    # 收件箱列表、排序、未读徽标全都直接读这几列，不做实时聚合。
    # 客户组件、AI 回复、坐席回复、渠道 webhook 四条写入路径都经过这里——
    # 如果让各调用点自己维护，必然出现某条路径漏更新导致的列表不刷新。
    from kf_agent.models.conversation import Conversation

    conversation = await session.get(Conversation, conversation_id)
    if conversation is not None:
        conversation.last_message_id = msg.id
        # 这两个排序键必须用**数据库时钟**（与 created_at 的 server_default 同源）：
        # 收件箱按 coalesce(last_active_at, last_message_at, created_at) 排序，
        # 三个键跨了时钟域的话，应用与数据库之间哪怕几百毫秒的偏差（容器时钟
        # 漂移很常见）都会让"刚回复过的会话"排到后面。写 func.now() 后 refresh
        # 把真实时间值回填进实例，调用方继续读到的仍是 datetime。
        from sqlalchemy import func

        conversation.last_message_at = func.now()
        conversation.last_active_at = func.now()
        if content:
            # 列表页摘要只截 120 字，超出的部分在详情页才展示。
            conversation.last_message_summary = content[:120]
        # 未读计数加在"对方"一侧：客户发消息则坐席未读加一，反之亦然。
        if sender_type == "customer":
            conversation.agent_unread_count = (conversation.agent_unread_count or 0) + 1
        else:
            conversation.customer_unread_count = (
                (conversation.customer_unread_count or 0) + 1
            )
        await session.flush()
        await session.refresh(conversation)
    return msg, True


async def list_messages(
    session: AsyncSession,
    conversation_id: int,
    cursor: int = 0,
    limit: int = 50,
) -> list[Message]:
    """按 id 游标分页拉取消息（升序）。

    用 id 游标而不是 offset：offset 分页在有新消息插入时会漏行或重复行，
    而客服会话是持续增长的流，这个问题一定会遇到。
    """
    query = (
        select(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.id > cursor,
        )
        .order_by(Message.id.asc())
        .limit(limit)
    )
    result = await session.execute(query)
    return list(result.scalars().all())


async def mark_read(session: AsyncSession, conversation_id: int, message_id: int) -> int:
    """把 message_id 之前的消息标记为已读，返回更新条数。

    只处理 ``read_at`` 为空的行：重复调用不会刷新已有时间戳，
    保住"首次被读"这个更有价值的时间信息。
    """
    result = await session.execute(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.id <= message_id,
            Message.read_at.is_(None),
        )
    )
    messages = list(result.scalars().all())
    now = datetime.now(UTC)
    for msg in messages:
        msg.read_at = now
    return len(messages)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def message_to_dict(message: Message, *, sender_name: str = "") -> dict:
    """把消息行投影成前端 ``ImMessage``（小驼峰）。

    访客组件（``/api/message/list``）与坐席工作台
    （``/api/dashboard/conversation/message_list``）渲染的是同一份结构，
    所以投影函数放在这里，而不是各自在 API 模块里写一遍。
    """
    return {
        "id": message.id,
        "conversationId": message.conversation_id,
        "clientMsgId": message.client_msg_id,
        "workflowRunId": message.workflow_run_id,
        "senderType": message.sender_type,
        "senderId": message.sender_id,
        "senderName": sender_name,
        "senderAvatar": "",
        "content": message.content,
        "messageType": message.message_type,
        "payload": message.payload,
        "sendStatus": message.send_status,
        "sentAt": _iso(message.sent_at),
        "deliveredAt": _iso(message.delivered_at),
        "readAt": _iso(message.read_at),
        # 注意：客户已读与坐席已读目前共用同一个 read_at，属于当前实现的简化。
        # 若将来要区分双方已读状态，需要拆成两列，届时这里的四个字段要分别取值。
        "customerRead": message.read_at is not None,
        "customerReadAt": _iso(message.read_at),
        "agentRead": message.read_at is not None,
        "agentReadAt": _iso(message.read_at),
        "recalledAt": _iso(message.recalled_at),
        "quotedMessageId": message.quoted_message_id,
    }


async def message_views(session: AsyncSession, rows: list[Message]) -> list[dict]:
    """批量投影消息并补齐发送者昵称。

    刻意做成两次批量查询而不是逐条查：一屏 50 条消息若逐条查发送者，
    就是 50 次数据库往返，是最典型的 N+1 问题。
    """
    from kf_agent.models.agent import AIAgent
    from kf_agent.models.channel import Channel
    from kf_agent.models.conversation import Conversation
    from kf_agent.models.customer import Customer
    from kf_agent.models.user import User
    from kf_agent.repositories.conversation_repo import format_guest_display_name

    if not rows:
        return []

    customer_name = ""
    ai_agent_name = ""
    conversation = await session.get(Conversation, rows[0].conversation_id)
    if conversation is not None and conversation.customer_id:
        customer = await session.get(Customer, conversation.customer_id)
        if customer is not None:
            customer_name = format_guest_display_name(customer.name)
    if not customer_name and conversation is not None:
        customer_name = format_guest_display_name(conversation.customer_name)

    if conversation is not None and any(m.sender_type == "ai" for m in rows):
        ai_agent_id = conversation.ai_agent_id
        if not ai_agent_id and conversation.channel_id:
            channel = await session.get(Channel, conversation.channel_id)
            if channel is not None:
                ai_agent_id = channel.ai_agent_id
        if ai_agent_id:
            ai_agent = await session.get(AIAgent, ai_agent_id)
            if ai_agent is not None and ai_agent.name.strip():
                ai_agent_name = ai_agent.name.strip()

    agent_ids = {m.sender_id for m in rows if m.sender_type == "agent" and m.sender_id}
    agent_names: dict[int, str] = {}
    if agent_ids:
        result = await session.execute(
            select(User.id, User.nickname, User.username).where(User.id.in_(agent_ids))
        )
        agent_names = {uid: (nick or uname or "") for uid, nick, uname in result.all()}

    def _name(message: Message) -> str:
        """解析发送者展示名，兜底值保证前端永远有字可显示。"""
        if message.sender_type == "customer":
            return customer_name or "客户"
        if message.sender_type == "agent":
            return agent_names.get(message.sender_id, "") or "客服"
        if message.sender_type == "ai":
            return ai_agent_name or "智能客服"
        return "系统"

    return [message_to_dict(m, sender_name=_name(m)) for m in rows]
