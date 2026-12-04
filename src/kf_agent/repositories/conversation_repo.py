"""会话仓储（补齐 P1 阶段缺口）：真正的"创建或匹配 / 查询 / 关闭"实现。

这一层的核心难点不在 CRUD，而在"什么时候该复用已有会话、什么时候该新建"。
判断错了会出现两种典型故障：访客刷新页面就多出一条会话（客服看到一堆碎会话），
或者两个不同问题被塞进同一个会话（上下文串味）。

另一个隐性职责是**投影维护**：收件箱列表、排序、未读红点读的都是会话行上的
冗余字段，而不是实时聚合消息表。所有写消息的路径都必须经过这里同步更新，
否则必然出现"有新消息但列表不更新"的问题。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.domain.conversation_status import ConversationStatus
from kf_agent.models.channel import Channel
from kf_agent.models.conversation import Conversation
from kf_agent.models.customer import Customer

_GUEST_NAME_RE = re.compile(r"^(?:guest|visitor)(?:[_-](.+))?$", re.IGNORECASE)
_UUID_LIKE_RE = re.compile(
    r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$|^[0-9a-f]{32}$",
    re.IGNORECASE,
)


def format_guest_display_name(raw_name: str | None) -> str:
    """把自动生成的英文访客占位名（guest / guest_xxx / guest-xxx / Visitor-xxx）转为中文显示。"""
    text = (raw_name or "").strip()
    if not text:
        return ""
    match = _GUEST_NAME_RE.match(text)
    if not match:
        return text
    suffix = (match.group(1) or "").strip()
    if not suffix:
        return "访客"
    if _UUID_LIKE_RE.match(suffix):
        return f"访客-{suffix[:8]}"
    return f"访客-{suffix}"


def _camel(s: str) -> str:
    """下划线命名转小驼峰（数据库列名 → 前端字段名）。"""
    parts = s.split("_")
    return parts[0] + "".join(p.title() for p in parts[1:])


def conversation_to_dict(conv: Conversation) -> dict:
    """把会话模型投影成前端 ``ImConversation`` 结构（小驼峰）。"""
    data = {
        "id": conv.id,
        "channelId": conv.channel_id or 0,
        "customerName": format_guest_display_name(conv.customer_name),
        "status": conv.status,
        "serviceMode": conv.service_mode,
        "priority": conv.priority,
        "currentAssigneeId": conv.current_assignee_id or 0,
        "currentTeamId": conv.current_team_id,
        "lastMessageId": conv.last_message_id or 0,
        "lastMessageAt": conv.last_message_at.isoformat() if conv.last_message_at else None,
        "lastActiveAt": conv.last_active_at.isoformat() if conv.last_active_at else None,
        "lastMessageSummary": conv.last_message_summary,
        "customerUnreadCount": conv.customer_unread_count,
        "agentUnreadCount": conv.agent_unread_count,
        "closedAt": conv.closed_at.isoformat() if conv.closed_at else None,
        "createdAt": conv.created_at.isoformat() if conv.created_at else None,
    }
    return data


async def read_cursors(session: AsyncSession, conversation_id: int) -> dict[str, Any]:
    """读取双方各自的"已读到哪条"游标。

    这些游标存在独立的读状态表里，不在会话行上。
    前端组件靠它们计算未读徽标，因此即使没有未读也必须返回四个字段（默认 0），
    字段缺失会让前端渲染报错。
    """
    from kf_agent.models.conversation import ConversationReadState

    rows = (
        await session.execute(
            select(ConversationReadState).where(
                ConversationReadState.conversation_id == conversation_id
            )
        )
    ).scalars().all()
    cursors: dict[str, Any] = {
        "customerLastReadMessageId": 0,
        "customerLastReadAt": None,
        "agentLastReadMessageId": 0,
        "agentLastReadAt": None,
    }
    for row in rows:
        if row.reader_type == "customer":
            cursors["customerLastReadMessageId"] = row.last_read_message_id or 0
            cursors["customerLastReadAt"] = (
                row.last_read_at.isoformat() if row.last_read_at else None
            )
        elif row.reader_type == "agent":
            cursors["agentLastReadMessageId"] = row.last_read_message_id or 0
            cursors["agentLastReadAt"] = (
                row.last_read_at.isoformat() if row.last_read_at else None
            )
    return cursors


async def upsert_read_cursor(
    session: AsyncSession, conversation_id: int, reader_type: str, message_id: int
) -> None:
    """推进某一方的已读游标，**只进不退**。

    为什么必须单调：前端可能因网络乱序先收到新消息的已读回执、再收到旧消息的，
    如果按到达顺序直接覆盖，未读数会突然变大，用户会看到"红点越读越多"。
    """
    from datetime import datetime

    from kf_agent.models.conversation import ConversationReadState

    row = (
        await session.execute(
            select(ConversationReadState).where(
                ConversationReadState.conversation_id == conversation_id,
                ConversationReadState.reader_type == reader_type,
                # reader_id=0 表示"这一方整体的游标"，不区分具体坐席。
                ConversationReadState.reader_id == 0,
            )
        )
    ).scalars().first()
    now = datetime.now(UTC)
    if row is None:
        session.add(
            ConversationReadState(
                conversation_id=conversation_id,
                reader_type=reader_type,
                reader_id=0,
                last_read_message_id=message_id,
                last_read_at=now,
            )
        )
    elif (row.last_read_message_id or 0) < message_id:
        row.last_read_message_id = message_id
        row.last_read_at = now
    await session.flush()


async def conversation_view(session: AsyncSession, conv: Conversation) -> dict[str, Any]:
    """``ImConversation`` 视图 = 会话行投影 + 已读游标。"""
    data = conversation_to_dict(conv)
    data.update(await read_cursors(session, conv.id))
    return data


async def get_channel_by_external_id(session: AsyncSession, channel_id: str) -> Channel | None:
    """按渠道标识查渠道，兼容"数字主键"与"业务编码"两种前端传法。"""
    # 先按数字主键试；前端有时传的是渠道 code 而不是 id。
    try:
        cid = int(channel_id)
        result = await session.execute(select(Channel).where(Channel.id == cid))
        channel = result.scalar_one_or_none()
        if channel:
            return channel
    except ValueError:
        pass
    result = await session.execute(select(Channel).where(Channel.channel_id == channel_id))
    return result.scalar_one_or_none()


async def find_or_create_customer(
    session: AsyncSession,
    channel_id: str,
    external_id: str | None,
    name: str = "",
    channel_db_id: int = 0,
) -> Customer:
    """按（渠道, 外部访客 id）查找客户，找不到则新建。"""
    if external_id:
        result = await session.execute(
            select(Customer).where(
                Customer.external_id == external_id,
                Customer.channel_id == channel_db_id,
            )
        )
        existing = result.scalars().first()
        if existing:
            # 已被合并的访客必须重定向到主客户，否则下一条消息又会把
            # 这个别名当成一个新身份重新激活，合并等于白做。
            if existing.merged_into_id:
                canonical = await session.get(Customer, int(existing.merged_into_id))
                if canonical is not None:
                    return canonical
            # 前端组件可能在后续访问时才带上 ``X-External-Name``，此时补写昵称。
            if name and existing.name != name:
                existing.name = name[:128]
                await session.flush()
            return existing

    now = datetime.now(UTC)
    fallback_name = format_guest_display_name(external_id) if external_id else f"访客-{channel_id}"
    customer = Customer(
        user_id=0,
        external_id=external_id or "",
        channel_id=channel_db_id,
        # 三级兜底命名：给的名字 > 外部 id（guest 自动转中文）> 渠道 + 访客占位名。
        name=(format_guest_display_name(name) or fallback_name)[:128],
        status=0,
        created_at=now,
        updated_at=now,
    )
    session.add(customer)
    await session.flush()
    return customer


async def create_or_match_conversation(
    session: AsyncSession,
    customer_id: int,
    channel_id: int | None,
    ai_agent_id: int | None,
) -> Conversation:
    """为该客户匹配一条进行中的会话，没有则新建。

    只匹配"进行中"状态（1/2/3），已关闭的会话不参与复用——
    否则客户隔一个月再来提问，会被塞进上次已经结束的会话里。
    """
    result = await session.execute(
        select(Conversation).where(
            Conversation.customer_id == customer_id,
            Conversation.status.in_([1, 2, 3]),  # 进行中
        ).order_by(Conversation.id.desc())
    )
    # 这里必须用 ``scalars().first()`` 而不是 ``scalar_one_or_none()``：
    # 一旦同一访客存在两条进行中会话，后者会抛 MultipleResultsFound，
    # 表现就是前端组件每次加载都 500。取最新一条是更合理的容错。
    existing = result.scalars().first()
    if existing:
        return existing

    customer = await session.get(Customer, customer_id)
    display_name = (
        format_guest_display_name(customer.name if customer is not None else "")
        or f"访客-{customer_id}"
    )

    now = datetime.now(UTC)
    conv = Conversation(
        customer_id=customer_id,
        channel_id=channel_id,
        ai_agent_id=ai_agent_id,
        customer_name=display_name[:128],
        status=ConversationStatus.AI_SERVING,
        service_mode=3,   # 默认 AI 服务模式
        priority=0,
        customer_unread_count=0,
        agent_unread_count=0,
        ai_reply_rounds=0,
        created_at=now,
        updated_at=now,
    )
    session.add(conv)
    await session.flush()
    return conv


async def get_conversation(session: AsyncSession, conv_id: int) -> Conversation | None:
    result = await session.execute(select(Conversation).where(Conversation.id == conv_id))
    return result.scalar_one_or_none()


async def close_conversation(session: AsyncSession, conv_id: int, reason: str = "") -> bool:
    """关闭会话，记录关闭时间与原因（原因会进统计报表）。"""
    conv = await get_conversation(session, conv_id)
    if not conv:
        return False
    conv.status = ConversationStatus.CLOSED
    conv.closed_at = datetime.now(UTC)
    conv.close_reason = reason
    await session.flush()
    return True
