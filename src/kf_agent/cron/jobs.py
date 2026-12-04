"""内置定时任务（P2-3）。

两个任务都是幂等的：超时清扫只回收已超时的分配，巡检只读并汇报。
因此把 cron 进程与发件箱 worker（同样会做清扫）并排运行是安全的——
重复执行不会造成二次回收或数据错乱。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.cron.registry import register_job
from kf_agent.models.outbox import OutboxRecord

logger = structlog.get_logger("kf_agent.cron.jobs")

#: 处于待发送/重试状态且超过此时长的行，会被上报为"卡住"。
STUCK_AFTER = timedelta(hours=1)

# 发件箱状态码到可读名称的映射，仅用于日志与汇报输出。
_OUTBOX_STATUS = {0: "pending", 1: "retry", 2: "done", 3: "dead"}


@register_job(
    "assignment.timeout_sweep",
    interval_seconds=max(settings.assignment_sweep_interval_s, 30.0),
    description="Recover conversations whose human assignee never answered",
)
async def assignment_timeout_sweep(session: AsyncSession) -> dict[str, Any]:
    from kf_agent.services.assignment import sweep_assignment_timeouts

    result = await sweep_assignment_timeouts(session)
    # 只有真的回收/重新排队了才打 info 日志，空闲轮次不刷屏。
    if result.get("reclaimed") or result.get("queued"):
        logger.info("cron.assignment_swept", **result)
    return result


@register_job(
    "outbox.inspection",
    interval_seconds=settings.cron_outbox_inspection_interval_s,
    description="Report outbox backlog, dead letters and stuck deliveries",
)
async def outbox_inspection(session: AsyncSession) -> dict[str, Any]:
    # 只读巡检：按状态聚合计数，再单独统计"长期卡住的"，不修改任何数据。
    rows = await session.execute(
        select(OutboxRecord.status, func.count()).group_by(OutboxRecord.status)
    )
    counts = {
        _OUTBOX_STATUS.get(int(status), str(status)): int(count)
        for status, count in rows.all()
    }

    cutoff = datetime.now(UTC) - STUCK_AFTER
    stuck = await session.execute(
        select(func.count()).select_from(OutboxRecord).where(
            OutboxRecord.status.in_((0, 1)),
            OutboxRecord.available_at < cutoff,
        )
    )
    stuck_count = int(stuck.scalar() or 0)
    result = {
        "counts": counts,
        "pending": counts.get("pending", 0),
        "retry": counts.get("retry", 0),
        "dead": counts.get("dead", 0),
        "stuck": stuck_count,
    }
    # 出现死信或卡住即升级为 warning，便于告警系统据此抓取。
    if result["dead"] or stuck_count:
        logger.warning("cron.outbox_backlog", **result)
    return result
