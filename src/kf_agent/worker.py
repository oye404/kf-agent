"""独立的 outbox 消费工作进程。

和 API 一起部署，命令用法：

    uv run python -m kf_agent.worker            # 持续消费
    uv run python -m kf_agent.worker --once     # 消费一批就退出
    uv run python -m kf_agent.worker --interval 0.5 --batch 50

职责划分很清晰：**API 只负责写 outbox 记录**（在业务事务里），
**这个进程负责让投递真正发生**。分开部署带来两个好处：
渠道回调量激增时不会拖慢客户回复链路；任意一侧重启都不会丢记录。

关闭采用优雅停机：收到 SIGTERM/SIGINT 后先把手上这一批处理完再退出，
因此重新部署不会把一条投递到一半的消息切断。
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys

import structlog

from kf_agent.config import settings
from kf_agent.infra.db import get_engine, get_session_factory
from kf_agent.outbox import OutboxWorker
from kf_agent.outbox.handlers import build_handlers

logger = structlog.get_logger("kf_agent.worker")


async def run(
    *,
    once: bool = False,
    interval: float = 1.0,
    batch: int = 20,
    stop: asyncio.Event | None = None,
) -> int:
    """消费 outbox 直到收到停止信号（或只跑一批），返回执行批次数。

    两个循环都要能扛住异常：数据库连不上、单批处理失败都只记日志然后继续。
    这个进程一旦退出，整个平台的异步投递就停了，因此"活着"比"快"重要得多。
    """
    stop = stop or asyncio.Event()
    worker = OutboxWorker(build_handlers())
    factory = get_session_factory()

    logger.info(
        "outbox.worker_started",
        handlers=sorted(worker.handlers),
        interval_s=interval,
        batch=batch,
        once=once,
        environment=settings.environment,
    )

    batches = 0
    next_sweep = 0.0
    while not stop.is_set():
        processed = 0
        try:
            async with factory() as session:
                try:
                    processed = await worker.drain_once(session, batch=batch)
                    await session.commit()
                except Exception as exc:  # noqa: BLE001 - 循环必须存活
                    await session.rollback()
                    logger.warning("outbox.drain_failed", error=str(exc)[:300])
        except Exception as exc:  # noqa: BLE001 - 数据库不可用，继续等待
            logger.warning("outbox.session_failed", error=str(exc)[:300])

        batches += 1
        if processed:
            logger.info("outbox.batch_drained", processed=processed, batches=batches)

        # 回收无人响应的人工分配。
        # 放在这个进程而不是 API 里执行，是因为 API 往往多副本，
        # 每个副本都去扫一遍会重复处理同一批会话。
        loop_now = asyncio.get_running_loop().time()
        if settings.assignment_sweep_interval_s > 0 and loop_now >= next_sweep:
            next_sweep = loop_now + settings.assignment_sweep_interval_s
            try:
                from kf_agent.services.assignment import sweep_assignment_timeouts

                async with factory() as session:
                    result = await sweep_assignment_timeouts(session)
                    await session.commit()
                if result.get("reclaimed") or result.get("queued"):
                    logger.info("assignment.sweep", **result)
            except Exception as exc:  # noqa: BLE001 - 回收失败不能影响消息投递
                logger.warning("assignment.sweep_failed", error=str(exc)[:300])

        if once:
            break
        try:
            # 用"等待停止事件"代替 sleep：收到停机信号能立即醒来，
            # 不必等满一个轮询间隔。
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass

    logger.info("outbox.worker_stopped", batches=batches)
    return batches


def _install_signal_handlers(stop: asyncio.Event) -> None:
    """注册优雅停机信号。

    Unix 上走事件循环的信号处理；Windows 不支持，退化为同步注册。
    两条路径都不能省，否则在不同系统上表现不一致。
    """
    loop = asyncio.get_running_loop()

    def _request_stop(signame: str) -> None:
        logger.info("outbox.shutdown_requested", signal=signame)
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop, sig.name)
        except (NotImplementedError, RuntimeError):  # pragma: no cover - Windows
            signal.signal(sig, lambda *_: stop.set())


async def _main(args: argparse.Namespace) -> int:
    stop = asyncio.Event()
    _install_signal_handlers(stop)
    try:
        await run(once=args.once, interval=args.interval, batch=args.batch, stop=stop)
    finally:
        # 释放连接池，让进程能干净退出（否则容器里会看到残留连接）。
        await get_engine().dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kf_agent.worker", description=__doc__)
    parser.add_argument("--once", action="store_true", help="drain one batch and exit")
    parser.add_argument("--interval", type=float, default=1.0, help="poll interval (s)")
    parser.add_argument("--batch", type=int, default=20, help="records per batch")
    args = parser.parse_args(argv)
    return asyncio.run(_main(args))


if __name__ == "__main__":
    sys.exit(main())
