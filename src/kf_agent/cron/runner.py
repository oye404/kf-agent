"""带分布式锁与持久化历史的定时任务执行器（P2-3）。

一次执行分四步：

1. 先往 ``t_cron_job_run`` 写一条 ``running`` 记录（看板历史即来源于此）；
2. 取一个以任务名为键的 Postgres **事务级咨询锁**——第二个副本会拿到
   ``skipped`` 而非重复执行；
3. 在保存点（savepoint）内运行处理器，失败时只回滚它自己的写入，
   而失败记录得以保留；
4. 失败时向 ``KF_AGENT_CRON_ALERT_WEBHOOK`` 告警（并写日志）——"清扫任务
   悄悄挂掉却无人知晓"正是本框架要杜绝的事故。

事务由调用方持有：先跑任务，再提交。事务结束时咨询锁会自动释放，
因此即便进程崩溃也不会留下死锁。
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.cron.registry import CronJob, get_job, registered_jobs
from kf_agent.models.cron import CronJobRun

logger = structlog.get_logger("kf_agent.cron")

#: 计算下次到期时间时，只有这些状态才算"任务已跑过"（running 不算）。
_FINISHED = ("succeeded", "failed")


def _aware(value: datetime) -> datetime:
    """确保时间是带时区的；若驱动返回 naive 时间，一律按 UTC 处理。"""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return _aware(value).isoformat() if value else None


async def _acquire_lock(session: AsyncSession, job_name: str) -> bool:
    """返回本次事务是否可以执行 ``job_name``。

    ``pg_try_advisory_xact_lock`` 立即返回、在提交时释放，所以崩溃的副本
    不会把任务永久锁死，多个副本同时调度时只有一个能真正执行。
    """
    acquired = await session.execute(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"kf-agent:cron:{job_name}"},
    )
    return bool(acquired.scalar())


async def _alert(job: CronJob, run: CronJobRun, error: str) -> None:
    """上报一次失败执行。绝不抛异常——调度器必须继续运转。"""
    if not settings.cron_alert_webhook:
        # 未配置 webhook 时退化为写日志，保证失败至少可见。
        logger.warning(
            "cron.job_failed",
            job=job.name,
            run_id=run.id,
            error=error[:300],
        )
        return
    payload = {
        "job": job.name,
        "runId": run.id,
        "status": "failed",
        "error": error[:1000],
        "startedAt": _iso(run.started_at),
        "environment": settings.environment,
    }
    try:
        import httpx

        # trust_env=False：不读取代理环境变量，避免内网告警被代理拦截或绕路。
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            await client.post(settings.cron_alert_webhook, json=payload)
        logger.warning("cron.job_failed_alerted", job=job.name, run_id=run.id)
    except Exception as exc:  # noqa: BLE001 - 告警是尽力而为，失败也不能影响主流程
        logger.warning(
            "cron.alert_failed",
            job=job.name,
            run_id=run.id,
            error=str(exc)[:300],
        )


async def run_job(
    session: AsyncSession,
    name: str,
    *,
    triggered_by: str = "scheduler",
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行单个任务并记录结果。不提交事务（由调用方负责）。"""
    job = get_job(name)
    started_wall = now or datetime.now(UTC)
    started = time.perf_counter()
    # 先落 running 行：万一进程在中途崩溃，历史里也能看到"开始过但未完成"。
    run = CronJobRun(
        job_name=job.name,
        status="running",
        triggered_by=triggered_by,
        started_at=started_wall,
        output="{}",
    )
    session.add(run)
    await session.flush()

    if not await _acquire_lock(session, job.name):
        # 拿不到锁说明别的副本正在跑同一任务，本副本记为 skipped 而非失败。
        run.status = "skipped"
        run.ended_at = datetime.now(UTC)
        run.output = json.dumps({"reason": "lock held by another worker"}, ensure_ascii=False)
        await session.flush()
        logger.info("cron.job_skipped", job=job.name, run_id=run.id)
        return {
            "job": job.name,
            "runId": run.id,
            "status": "skipped",
            "durationMs": 0,
        }

    output: dict[str, Any] = {}
    error = ""
    status = "succeeded"
    try:
        # 保存点内的失败只回滚任务自身的写入，不影响 run 记录的落库。
        async with session.begin_nested():
            output = (
                await asyncio.wait_for(
                    job.handler(session), timeout=max(job.timeout_seconds, 1)
                )
                or {}
            )
    except TimeoutError:
        status = "failed"
        error = f"timed out after {job.timeout_seconds}s"
    except Exception as exc:  # noqa: BLE001 - 任务失败要记录而非向上抛
        status = "failed"
        error = f"{type(exc).__name__}: {exc}"

    # 结果字段按列宽截断，防止超长输出把整行写入搞失败。
    run.status = status
    run.error = error[:4000]
    run.output = json.dumps(output, ensure_ascii=False, default=str)[:16000]
    run.ended_at = datetime.now(UTC)
    run.duration_ms = int((time.perf_counter() - started) * 1000)
    await session.flush()

    if status == "failed":
        await _alert(job, run, error)
    else:
        logger.info(
            "cron.job_succeeded",
            job=job.name,
            run_id=run.id,
            duration_ms=run.duration_ms,
        )
    return {
        "job": job.name,
        "runId": run.id,
        "status": status,
        "durationMs": run.duration_ms,
        "output": output,
        "error": error,
    }


async def _last_started(session: AsyncSession) -> dict[str, datetime]:
    # 取每个任务最后一次"已结束"（成功或失败）的开始时间，用于判断是否到期。
    rows = await session.execute(
        select(CronJobRun.job_name, func.max(CronJobRun.started_at))
        .where(CronJobRun.status.in_(_FINISHED))
        .group_by(CronJobRun.job_name)
    )
    return {name: _aware(started) for name, started in rows.all() if started}


async def due_jobs(
    session: AsyncSession, *, now: datetime | None = None
) -> list[CronJob]:
    """返回距上次结束执行已超过自身调度周期的任务。"""
    moment = now or datetime.now(UTC)
    last = await _last_started(session)
    due: list[CronJob] = []
    for job in registered_jobs():
        # 周期 <= 0 视为"不参与自动调度"（例如仅允许手动触发）。
        if job.interval_seconds <= 0:
            continue
        previous = last.get(job.name)
        # 从未执行过也算到期，保证首次部署即可启动。
        if previous is None or moment - previous >= timedelta(seconds=job.interval_seconds):
            due.append(job)
    return due


async def run_due(
    session: AsyncSession, *, now: datetime | None = None
) -> list[dict[str, Any]]:
    """在当前事务中执行所有到期任务。"""
    return [
        await run_job(session, job.name, now=now) for job in await due_jobs(session, now=now)
    ]
