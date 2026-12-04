"""定时任务调度器命令行入口——``python -m kf_agent.cron``。"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
from typing import Any

import structlog

from kf_agent.config import settings
from kf_agent.cron import jobs as _jobs  # noqa: F401 - 导入即注册内置任务
from kf_agent.cron.registry import registered_jobs
from kf_agent.cron.runner import run_due, run_job
from kf_agent.infra.db import get_session_factory

logger = structlog.get_logger("kf_agent.cron")


async def run(
    *,
    once: bool = False,
    interval: float = 15.0,
    names: list[str] | None = None,
    stop: asyncio.Event | None = None,
) -> list[dict[str, Any]]:
    """运行到期任务（或指定的任务），直到 ``stop`` 被置位。"""
    stop = stop or asyncio.Event()
    factory = get_session_factory()
    results: list[dict[str, Any]] = []

    logger.info(
        "cron.scheduler_started",
        jobs=[job.name for job in registered_jobs()],
        interval_s=interval,
        once=once,
        environment=settings.environment,
    )

    while not stop.is_set():
        batch: list[dict[str, Any]] = []
        try:
            # 每个批次独立开一个会话与事务，批次之间互不连坐。
            async with factory() as session:
                try:
                    if names:
                        # 指定任务名时无条件执行，跳过"是否到期"的判定。
                        batch = [
                            await run_job(session, name, triggered_by="cli")
                            for name in names
                        ]
                    else:
                        batch = await run_due(session)
                    await session.commit()
                except Exception:  # noqa: BLE001 - 调度器必须存活，不能被单个批次拖死
                    await session.rollback()
                    logger.exception("cron.batch_failed")
        except Exception as exc:  # noqa: BLE001 - 数据库暂时不可用时也不能退出
            logger.warning("cron.session_failed", error=str(exc)[:300])

        for result in batch:
            logger.info(
                "cron.job_finished",
                job=result["job"],
                status=result["status"],
                duration_ms=result.get("durationMs", 0),
            )
        results.extend(batch)
        if once:
            break
        # 用事件等待兼作可中断的睡眠：收到停止信号会立即醒来而不是睡满间隔。
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass

    logger.info("cron.scheduler_stopped", runs=len(results))
    return results


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()

    def _request_stop(signame: str) -> None:
        logger.info("cron.shutdown_requested", signal=signame)
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop, sig.name)
        except (NotImplementedError, RuntimeError):  # pragma: no cover - windows 不支持
            # Windows 的事件循环不支持 add_signal_handler，退回同步信号处理。
            signal.signal(sig, lambda *_: stop.set())


async def _main(args: argparse.Namespace) -> int:
    if args.list:
        for job in registered_jobs():
            print(f"{job.name}\t{job.interval_seconds:g}s\t{job.description}")
        return 0

    names = list(args.job or [])
    # 先校验任务名再启动：拼错的任务名应当立刻报错，而不是静默地什么都不跑。
    unknown = [name for name in names if name not in {j.name for j in registered_jobs()}]
    if unknown:
        print(json.dumps({"error": f"unknown job(s): {', '.join(unknown)}"}))
        return 2

    stop = asyncio.Event()
    _install_signal_handlers(stop)
    results = await run(
        once=args.once, interval=args.interval, names=names, stop=stop
    )
    if args.json:
        print(json.dumps(results, ensure_ascii=False, default=str))
    # 只要有任一任务失败，退出码非零，便于外部编排系统感知。
    return 1 if any(result["status"] == "failed" for result in results) else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="kf-agent scheduled jobs")
    parser.add_argument("--once", action="store_true", help="run due jobs once and exit")
    parser.add_argument(
        "--interval",
        type=float,
        default=settings.cron_interval_s,
        help="seconds between due checks",
    )
    parser.add_argument(
        "--job",
        action="append",
        help="run this job unconditionally (repeatable); default runs due jobs",
    )
    parser.add_argument("--list", action="store_true", help="list registered jobs")
    parser.add_argument("--json", action="store_true", help="print run results as JSON")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
