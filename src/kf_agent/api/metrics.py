"""Prometheus 指标端点与请求计数中间件。

刻意只保留低基数标签（method + status），**不给路径打标签**——把含 ID 的
原始路径打进 Prometheus 会瞬间撑爆时间序列基数。业务级计数器单独声明
（消息量、AI 轮次结果），由业务代码打点。

端点默认关闭（``metrics_enabled=false``）；开启后建议配合
``metrics_token``（monitoring 端以 ``Authorization: Bearer <token>`` 抓取），
避免把内部指标暴露到公网。
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

from kf_agent.config import settings

# 进程级 registry：多副本各自暴露自己的指标，由 Prometheus 按实例聚合。
registry = CollectorRegistry(auto_describe=True)

http_requests_total = Counter(
    "kf_http_requests_total",
    "HTTP requests processed",
    ("method", "status"),
    registry=registry,
)
http_request_duration_seconds = Histogram(
    "kf_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ("method",),
    registry=registry,
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
messages_total = Counter(
    "kf_messages_total",
    "Messages persisted",
    ("sender_type",),
    registry=registry,
)
ai_turns_total = Counter(
    "kf_ai_turns_total",
    "AI turns executed or skipped",
    ("result",),
    registry=registry,
)

router = APIRouter()


class MetricsMiddleware:
    """请求计数 + 延迟直方图，挂在最内层（贴着应用，覆盖全部真实处理）。"""

    def __init__(self, app) -> None:  # noqa: ANN001 - ASGI 约定
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] != "http" or not settings.metrics_enabled:
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "").upper() or "GET"
        start = time.perf_counter()

        async def send_wrapper(message) -> None:  # noqa: ANN001
            if message["type"] == "http.response.start":
                status = str(message["status"])
                http_requests_total.labels(method=method, status=status).inc()
                http_request_duration_seconds.labels(method=method).observe(
                    time.perf_counter() - start
                )
            await send(message)

        await self.app(scope, receive, send_wrapper)


@router.get("/api/metrics", response_model=None)
async def metrics_endpoint(
    authorization: str | None = Header(None),
) -> Response:
    """Prometheus 抓取端点；配置了 ``metrics_token`` 时必须携带。"""
    expected = (settings.metrics_token or "").strip()
    if expected:
        provided = (authorization or "").removeprefix("Bearer ").strip()
        if provided != expected:
            return JSONResponse(
                status_code=401,
                content={"success": False, "errorCode": 100401, "message": "metrics token required"},
            )
    return Response(
        content=generate_latest(registry),
        media_type=CONTENT_TYPE_LATEST,
    )
