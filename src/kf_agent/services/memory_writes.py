"""Mem0 冷写入 outbox 任务的生产者侧。

``outbox/handlers.py`` 早就会把事实写进长期记忆，但从没人往队列里投过这个任务，
于是处理器成了死代码、对话永远进不了 Mem0。现在 AI 回复路径会在每轮结束时投递
一条记录；由于它与被总结的那条消息处于同一事务，进程重启也不会丢。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.outbox import OutboxMessage, OutboxWriter


async def enqueue_memory_cold_write(
    session: AsyncSession,
    *,
    user_id: int,
    user_content: str,
    reply_text: str,
    run_id: Any = None,
    aggregate_id: str = "",
) -> None:
    """把（客户发言, AI 回复）这一对排进长期记忆队列。

    空回复与匿名访客直接跳过：没有 user_id 的记忆条目日后无法被召回，
    写进去只是白花 API 调用。
    """
    if not user_id or not (reply_text or "").strip():
        return
    messages = [
        {"role": "user", "content": user_content},
        {"role": "assistant", "content": reply_text},
    ]
    await OutboxWriter(session).enqueue(
        OutboxMessage(
            task_type="mem0.cold_write",
            payload={
                "userId": int(user_id),
                "messages": messages,
                "runId": run_id,
            },
            # 聚合 id 默认按用户归组，便于追踪同一用户的记忆写入进度。
            aggregate_id=aggregate_id or f"memory:{user_id}",
        )
    )


__all__ = ["enqueue_memory_cold_write"]
