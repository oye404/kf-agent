"""健康检查接口。

两个探针各有分工：

- ``GET /api/health`` —— **存活探针**。刻意不查数据库、不查 Redis：
  探针只关心"进程是否还能处理请求"，把依赖状态也算进来会导致
  下游抖动时全量实例被摘除，反而放大故障。
- ``GET /api/health/ready`` —— **就绪探针**。真实探测各依赖并返回逐项
  状态；数据库不可达时返回 503，编排层据此停止向本实例导流。
  这是公网部署前补上的盲区——此前没有任何端点反映依赖健康。
"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from kf_agent.config import settings
from kf_agent.schemas.api import HealthResponse
from kf_agent.schemas.common import JsonResult

router = APIRouter()


@router.get("/api/health", response_model=JsonResult[HealthResponse])
async def health_check() -> JsonResult[HealthResponse]:
    return JsonResult(data=HealthResponse(status="ok", version="0.1.0"))


async def _check_db() -> tuple[str, float]:
    from sqlalchemy import text

    from kf_agent.infra.db import get_engine

    start = time.monotonic()
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
    return "ok", round(time.monotonic() - start, 3)


async def _check_redis() -> tuple[str, float]:
    from kf_agent.infra.redis import get_redis

    start = time.monotonic()
    await get_redis().ping()
    return "ok", round(time.monotonic() - start, 3)


async def _check_qdrant() -> tuple[str, float]:
    from qdrant_client import QdrantClient

    start = time.monotonic()
    client = QdrantClient(
        host=settings.qdrant_host,
        port=settings.qdrant_port,
        timeout=settings.health_probe_timeout_s,
    )
    await asyncio.to_thread(client.get_collections)
    return "ok", round(time.monotonic() - start, 3)


def _probe(coro):  # noqa: ANN001 - (name, coroutine) -> (name, status, seconds)
    async def run():
        name, coro_fn = coro
        try:
            status, seconds = await asyncio.wait_for(
                coro_fn(), timeout=settings.health_probe_timeout_s
            )
            return name, status, seconds
        except Exception as exc:  # noqa: BLE001 - 探针必须把失败变成状态而不是异常
            return name, f"error: {str(exc)[:80]}", None

    return run()


@router.get("/api/health/ready", response_model=None)
async def health_ready() -> JSONResponse:
    """就绪探针：逐项探测依赖，数据库不可达时 503。"""
    checks: dict[str, dict] = {}
    for coro in (
        ("db", _check_db),
        ("redis", _check_redis),
        ("qdrant", _check_qdrant),
    ):
        name, status, seconds = await _probe(coro)
        checks[name] = {"status": status, **({"seconds": seconds} if seconds is not None else {})}

    # Redis/Qdrant 各有内存/词法降级路径，挂了是 degraded 不是 down；
    # 数据库是唯一硬依赖（CLAUDE.md 架构约定），挂了才拒绝导流。
    db_ok = checks["db"]["status"] == "ok"
    overall = "ok" if db_ok else "down"
    if db_ok and any(c["status"] != "ok" for c in checks.values()):
        overall = "degraded"
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={"status": overall, "checks": checks, "version": "0.1.0"},
    )
