"""会话参与者簿记。

``t_conversation_participant`` 之前只有读（会话详情视图会 join 它），没有任何
写入，结果工作台上每个会话的参与者列表都是空的。本模块补上写侧：
每个（会话, 参与者）组合保持一行，重新加入时把旧行"复活"而不是新增。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.conversation import ConversationParticipant


async def join_participant(
    session: AsyncSession,
    conversation_id: int,
    *,
    participant_type: str,
    participant_id: int,
    external_id: str = "",
) -> ConversationParticipant:
    """幂等的"已在该会话中"标记。

    之前离开过的参与者走复活路径而非插入新行，否则同一个坐席反复进出会把
    参与者列表越撑越长。复活时会重置 ``joined_at``，让"在场时长"从本次进入算起。
    """
    row = (
        await session.execute(
            select(ConversationParticipant)
            .where(
                ConversationParticipant.conversation_id == int(conversation_id),
                ConversationParticipant.participant_type == participant_type,
                ConversationParticipant.participant_id == int(participant_id),
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    now = datetime.now(UTC)
    if row is None:
        row = ConversationParticipant(
            conversation_id=int(conversation_id),
            participant_type=participant_type,
            participant_id=int(participant_id),
            external_participant_id=(external_id or "")[:128],
            joined_at=now,
            status=0,
        )
        session.add(row)
    else:
        if row.status != 0:
            row.status = 0
            row.left_at = None
            row.joined_at = now
        # 只补空缺的外部标识，不覆盖已有值：已有标识可能来自更权威的渠道回调。
        if external_id and not row.external_participant_id:
            row.external_participant_id = external_id[:128]
    await session.flush()
    return row


async def leave_participants(
    session: AsyncSession,
    conversation_id: int,
    *,
    participant_type: str | None = None,
) -> int:
    """把会话内仍在场的参与者标记为已离开（通常发生在会话关闭时），返回受影响行数。

    不传 ``participant_type`` 时清理全部类型；只处理 ``status == 0`` 的行，
    重复调用不会刷新已离开者的离开时间。
    """
    stmt = select(ConversationParticipant).where(
        ConversationParticipant.conversation_id == int(conversation_id),
        ConversationParticipant.status == 0,
    )
    if participant_type:
        stmt = stmt.where(ConversationParticipant.participant_type == participant_type)
    rows = (await session.execute(stmt)).scalars().all()
    now = datetime.now(UTC)
    for row in rows:
        row.status = 1
        row.left_at = now
    if rows:
        await session.flush()
    return len(rows)


__all__ = ["join_participant", "leave_participants"]
