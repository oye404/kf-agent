"""会话事件日志与用户通知。

这两张表在引入本模块之前就已存在，但没有任何代码往里写：事件日志根本没有生产者，
消息铃铛里只有管理员手工造的数据。现在业务动作（抢占、派单、工单变更）统一走
这里的辅助函数，于是"改状态"和"留痕迹"发生在同一条代码路径上，
审计链与通知铃铛不会再漏记。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.conversation import ConversationEventLog
from kf_agent.models.resource_store import DashboardResource
from kf_agent.outbox import OutboxMessage, OutboxWriter


async def record_event(
    session: AsyncSession,
    *,
    conversation_id: int,
    event_type: str,
    operator_type: str = "system",
    operator_id: int = 0,
    content: str = "",
    payload: dict[str, Any] | None = None,
    request_id: str = "",
) -> ConversationEventLog:
    """向 ``t_conversation_event_log`` 追加一行。

    调用方位于业务事务内部，因此业务回滚后事件也不会留下——"事件必须跟着业务
    一起成功或一起失败"。真正的审计容错交给 ``safe_record_event``：这里如实抛错，
    免得把结构性问题伪装成静默成功。
    """
    row = ConversationEventLog(
        conversation_id=int(conversation_id),
        request_id=request_id[:64],
        event_type=event_type[:64],
        operator_type=operator_type[:32],
        operator_id=int(operator_id or 0),
        content=(content or "")[:8000],
        payload=json.dumps(payload or {}, ensure_ascii=False, default=str),
    )
    session.add(row)
    await session.flush()
    return row


async def safe_record_event(session: AsyncSession, **kwargs: Any) -> None:
    """吞掉一切异常的 ``record_event``，用于回复热路径。

    回复热路径上的可观测性属于"锦上添花"：写日志失败最多丢一条痕迹，
    绝不能让客户拿不到回复。
    """
    try:
        await record_event(session, **kwargs)
    except Exception:  # noqa: BLE001 - 可观测性不能拖垮回复
        pass


def notification_payload(
    *,
    user_id: int,
    title: str,
    content: str = "",
    notification_type: str = "system",
    biz_type: str = "",
    biz_id: int = 0,
    action_url: str = "",
) -> dict[str, Any]:
    """构造前端 ``web/lib/api/notification.ts`` 消费的通知结构。

    字段名是对前端契约的硬承诺，改动这里等同于改接口协议。
    """
    return {
        "recipientUserId": int(user_id or 0),
        "title": title,
        "content": content,
        "notificationType": notification_type,
        "bizType": biz_type,
        "bizId": int(biz_id or 0),
        "actionUrl": action_url,
        "readAt": None,
        "createdAt": datetime.now(UTC).isoformat(),
    }


async def create_notification(
    session: AsyncSession,
    *,
    user_id: int,
    title: str,
    content: str = "",
    notification_type: str = "system",
    biz_type: str = "",
    biz_id: int = 0,
    action_url: str = "",
    push: bool = True,
) -> DashboardResource:
    """创建一条铃铛通知，并按需通过 outbox 推送。

    通知仍存放在通用资源表里：现有的铃铛列表/已读接口已经在读这张表，
    换存储的迁移成本远大于"给通知补上一个生产者"。推送走此前一直没人调用的
    ``ws.notification`` 处理器，因此实时提示与落库是同一份数据。
    """
    payload = notification_payload(
        user_id=user_id,
        title=title,
        content=content,
        notification_type=notification_type,
        biz_type=biz_type,
        biz_id=biz_id,
        action_url=action_url,
    )
    row = DashboardResource(
        resource="notification",
        name=title[:256],
        status=0,
        payload=json.dumps(payload, ensure_ascii=False, default=str),
    )
    session.add(row)
    await session.flush()

    if push:
        await OutboxWriter(session).enqueue(
            OutboxMessage(
                task_type="ws.notification",
                aggregate_id=f"notification:{row.id}",
                payload={
                    "room": "notification",
                    "payload": {
                        "type": "notification",
                        "data": {**payload, "id": row.id},
                    },
                },
            )
        )
    return row


async def notify_user(
    session: AsyncSession,
    *,
    user_id: int,
    title: str,
    **kwargs: Any,
) -> DashboardResource | None:
    """给指定用户发通知；user_id 为 0（未指派）时跳过，避免污染铃铛。"""
    if not int(user_id or 0):
        return None
    return await create_notification(session, user_id=int(user_id), title=title, **kwargs)


async def notify_conversation_assignee(
    session: AsyncSession,
    conversation_id: int,
    *,
    title: str,
    content: str = "",
    notification_type: str = "conversation",
) -> DashboardResource | None:
    """通知会话的当前负责人。

    会话不存在或尚无负责人时静默返回 None——派单前的通知没有收件人，
    这不是错误状态。
    """
    from kf_agent.models.conversation import Conversation

    conversation = await session.get(Conversation, conversation_id)
    if conversation is None or not conversation.current_assignee_id:
        return None
    return await notify_user(
        session,
        user_id=int(conversation.current_assignee_id),
        title=title,
        content=content,
        notification_type=notification_type,
        biz_type="conversation",
        biz_id=conversation_id,
        action_url=f"/dashboard/conversations?id={conversation_id}",
    )


async def unread_count(session: AsyncSession, user_id: int = 0) -> int:
    """统计未读通知数；传入 user_id 时只统计该收件人（含广播给所有人的 0）。

    通知以 JSON 存在 payload 里，无法在 SQL 层过滤，只能全量取出后逐条判断——
    当前量级够用；若通知表显著增长，需要把 ``readAt``/``recipientUserId``
    提成独立列并加索引。
    """
    rows = (
        await session.execute(
            select(DashboardResource).where(DashboardResource.resource == "notification")
        )
    ).scalars().all()
    count = 0
    for row in rows:
        try:
            payload = json.loads(row.payload or "{}")
        except json.JSONDecodeError:
            # 脏 payload 跳过而不是整表报错：一条坏数据不该让未读数接口 500。
            continue
        if payload.get("readAt"):
            continue
        if user_id and int(payload.get("recipientUserId", 0) or 0) not in (0, user_id):
            continue
        count += 1
    return count


__all__ = [
    "create_notification",
    "notification_payload",
    "notify_conversation_assignee",
    "notify_user",
    "record_event",
    "safe_record_event",
    "unread_count",
]
