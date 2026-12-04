"""定时任务注册表（P2-3）。

任务本身就是接收会话的普通异步函数；注册时一并带上调度周期与元信息，
使调度器与看板共用同一份事实来源：

    @register_job("outbox.inspection", interval_seconds=300)
    async def inspect(session): ...

    uv run python -m kf_agent.cron --once

注册是"装饰即生效"的：导入本模块即完成注册，无需额外的清单维护，
从而避免"注册表与实际任务两份清单对不上"的常见问题。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

JobHandler = Callable[[Any], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True)
class CronJob:
    name: str
    handler: JobHandler
    interval_seconds: float
    description: str = ""
    timeout_seconds: int = 600


# 进程内注册表：任务名 -> 任务定义。键为任务名，重名会被后注册者覆盖。
_JOBS: dict[str, CronJob] = {}


def register_job(
    name: str,
    *,
    interval_seconds: float,
    description: str = "",
    timeout_seconds: int = 600,
) -> Callable[[JobHandler], JobHandler]:
    """在 ``name`` 下注册 ``handler``。重复注册会直接替换旧任务（常用于测试或热更）。"""

    def decorator(handler: JobHandler) -> JobHandler:
        _JOBS[name] = CronJob(
            name=name,
            handler=handler,
            interval_seconds=interval_seconds,
            description=description,
            timeout_seconds=timeout_seconds,
        )
        return handler

    return decorator


def get_job(name: str) -> CronJob:
    try:
        return _JOBS[name]
    except KeyError:
        # 转成更明确的错误信息，同时用 from None 隐去原始 KeyError 噪音。
        raise KeyError(f"unknown cron job: {name}") from None


def registered_jobs() -> list[CronJob]:
    # 按名排序，保证 CLI 列表与调度顺序在不同进程间保持一致、可复现。
    return sorted(_JOBS.values(), key=lambda job: job.name)


def job_names() -> list[str]:
    return sorted(_JOBS)
