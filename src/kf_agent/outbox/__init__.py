"""可靠异步投递的 Outbox 模式（对应里程碑 M6）。

要解决的是分布式里最经典的"双写不一致"问题：业务数据已经落库，
但推送消息到外部渠道时网络断了——如果两者不在同一个事务里，
就会出现"库里说回复已发、客户实际没收到"。

解法：把"待发送"这件事和业务写入放进**同一个数据库事务**里一起提交。
事务成功则任务一定存在；随后由后台工作进程按至少一次语义把它投递出去，
靠幂等键避免重复投递给客户。

当前承载的任务类型：长期记忆冷写入、渠道消息推送、看板实时通知。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.outbox import OutboxRecord

# 处理函数签名：接收解码后的 payload，返回 True 表示"该标记完成"。
Handler = Callable[[dict[str, Any]], Awaitable[bool]]


def _logger():
    """惰性获取日志器，避免模块导入期就拉起 structlog 造成循环依赖。"""
    import structlog

    return structlog.get_logger("kf_agent.outbox")


@dataclass
class OutboxMessage:
    """一条待投递消息。"""

    task_type: str              # 任务类型，用它在 worker 里路由到处理函数
    payload: dict[str, Any]     # 业务载荷，会被序列化成 JSON
    aggregate_id: str = ""      # 聚合根 id，便于按业务对象排查
    max_attempts: int = 5       # 最大重试次数，超过即进死信


class OutboxWriter:
    """把任务写进 outbox，**必须在业务事务内调用**。

    只有和业务写共享事务，才能获得"要么都成功、要么都不存在"的保证。
    如果单独开事务写 outbox，就退化成一次普通的双写，问题原样存在。
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def enqueue(self, msg: OutboxMessage) -> OutboxRecord:
        record = OutboxRecord(
            task_id=f"tsk-{uuid.uuid4().hex[:16]}",
            task_type=msg.task_type,
            payload=json.dumps(msg.payload, ensure_ascii=False),
            aggregate_id=msg.aggregate_id,
            status=0,  # 0 表示待处理
            attempts=0,
            max_attempts=msg.max_attempts,
            available_at=datetime.now(UTC),
        )
        self.session.add(record)
        await self.session.flush()
        return record


class OutboxWorker:
    """消费 outbox 记录，失败按指数退避重试。"""

    def __init__(self, handlers: dict[str, Handler] | None = None) -> None:
        self.handlers = handlers or {}
        self._running = False

    def register(self, task_type: str, handler: Handler) -> None:
        self.handlers[task_type] = handler

    async def drain_once(self, session: AsyncSession, batch: int = 20) -> int:
        """处理一批到期记录，返回处理条数。

        并发安全的关键在 ``FOR UPDATE SKIP LOCKED``：多个消费者同时抢同一批记录时，
        每个只能拿到自己锁住的行，已被人处理的行会被直接跳过而不是排队等待。
        没有它，独立 worker 与进程内 drainer 会重复投递同一条消息——客户就会收到两遍。
        """
        now = datetime.now(UTC)
        stmt = (
            select(OutboxRecord)
            .where(
                OutboxRecord.status.in_([0, 1]),  # 待处理 或 待重试
                OutboxRecord.available_at <= now,
            )
            .order_by(OutboxRecord.id.asc())
            .limit(batch)
            .with_for_update(skip_locked=True)
        )

        result = await session.execute(stmt)
        records = list(result.scalars().all())
        processed = 0
        for rec in records:
            handler = self.handlers.get(rec.task_type)
            if not handler:
                # 没有对应处理函数说明是版本不匹配或已下线任务，
                # 重试一万次也不会出现处理函数，直接进死信等待人工处理。
                rec.status = 3  # 死信
                rec.last_error = f"no handler: {rec.task_type}"
                rec.processed_at = datetime.now(UTC)
                continue
            try:
                payload = json.loads(rec.payload or "{}")
                success = await handler(payload)
                if success:
                    rec.status = 2  # 已完成
                    rec.processed_at = datetime.now(UTC)
                else:
                    await self._retry(rec)
            except Exception as e:
                rec.last_error = str(e)[:500]
                await self._retry(rec)
            processed += 1
        await session.flush()
        return processed

    async def _retry(self, rec: OutboxRecord) -> None:
        """安排重试或转死信。

        退避策略为 2 的幂次方（2、4、8…秒）并封顶 300 秒：
        前几次快速重试能吃掉瞬时抖动，封顶则避免长时间故障时无限空转。
        """
        rec.attempts = (rec.attempts or 0) + 1
        if rec.attempts >= (rec.max_attempts or 5):
            rec.status = 3  # 死信，等人工介入
        else:
            rec.status = 1  # 待重试
            delay = min(2 ** rec.attempts, 300)
            rec.available_at = datetime.now(UTC) + timedelta(seconds=delay)

    async def run_loop(self, session_factory, interval_s: float = 1.0) -> None:
        """后台持续消费循环。

        单批失败只回滚本批并记日志，循环本身必须活下去——
        一旦循环退出，整个平台的异步投递就全停了，这是不可接受的故障。
        """
        self._running = True
        while self._running:
            async with session_factory() as session:
                try:
                    await self.drain_once(session)
                    await session.commit()
                except Exception as exc:  # noqa: BLE001 - 循环必须存活
                    await session.rollback()
                    _logger().warning("outbox.drain_failed", error=str(exc)[:300])
            await asyncio.sleep(interval_s)

    def stop(self) -> None:
        self._running = False


def sha256_bucket(key: str, buckets: int = 100) -> int:
    """稳定的灰度分桶：同一个 key 永远落到同一个桶。

    "稳定"是灰度发布的核心要求。如果每次都随机，同一个客户会时而走新版本
    时而走旧版本，问题现象变得不可复现，排查成本急剧上升。
    """
    import hashlib

    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % buckets


def is_rollout_eligible(key: str, rollout_percent: int) -> bool:
    """按灰度比例判断是否放量（需求 P-18，与 agent-desk 对齐）。"""
    if rollout_percent <= 0:
        return False
    if rollout_percent >= 100:
        return True
    return sha256_bucket(key) < rollout_percent
