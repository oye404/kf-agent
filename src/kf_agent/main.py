"""kf-agent 的 FastAPI 应用入口。

这里只做三件事：注册生命周期钩子、挂中间件、挂路由与静态目录。
业务逻辑一概不放在这里——入口文件一旦塞逻辑，测试就没法脱离完整应用去验证。

生命周期里有两个可选后台任务（进程内 outbox 消费、Redis 广播订阅），
它们都遵循同一条关闭原则：先发停止信号让任务自己收尾，超时才强制取消。
直接 cancel 会丢掉正在投递中的消息。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from kf_agent.api.router import api_router
from kf_agent.config import settings
from kf_agent.infra.observability import (
    init_langfuse,
)
from kf_agent.infra.observability import (
    shutdown as shutdown_langfuse,
)
from kf_agent.middleware.auth import DashboardAuthMiddleware
from kf_agent.middleware.cors import CORSMiddleware

__version__ = "0.1.0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动时初始化依赖，退出时按逆序收尾。"""
    # ---- 启动 ----
    init_langfuse()

    # Sentry 可选接入：DSN 未配置时零开销。放 lifespan 而不是模块顶层，
    # 保证测试创建多个 app 实例时也只初始化一次且可预期。
    if settings.sentry_dsn:
        try:
            import sentry_sdk

            sentry_sdk.init(
                dsn=settings.sentry_dsn,
                traces_sample_rate=settings.sentry_traces_sample_rate,
                environment=settings.environment,
            )
        except Exception:  # noqa: BLE001 - 观测组件故障不阻断服务启动
            pass

    outbox_task: asyncio.Task | None = None
    outbox_stop: asyncio.Event | None = None
    if settings.outbox_inline_worker:
        # 单进程部署（开发/演示）在应用内消费 outbox；
        # 生产环境跑独立的 ``python -m kf_agent.worker``，
        # 这样 API 重启不会中断消息投递。
        from kf_agent.worker import run as run_outbox

        outbox_stop = asyncio.Event()
        outbox_task = asyncio.create_task(
            run_outbox(
                interval=settings.outbox_poll_interval_s,
                stop=outbox_stop,
            )
        )

    # WebSocket 广播：每个副本一个订阅者，把 Redis 帧转发进本进程的本地房间
    # （未开启 ws_redis_enabled 时这里不做任何事）。
    from kf_agent.api.ws import redis_fanout_loop

    ws_stop = asyncio.Event()
    ws_task: asyncio.Task | None = None
    if settings.ws_redis_enabled:
        ws_task = asyncio.create_task(redis_fanout_loop(ws_stop))

    yield

    # ---- 关闭 ----
    # 顺序有讲究：先停订阅再停投递，最后才刷观测与释放连接池。
    ws_stop.set()
    if ws_task is not None:
        ws_task.cancel()
        try:
            await ws_task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 关闭阶段
            pass
    if outbox_stop is not None:
        outbox_stop.set()
    if outbox_task is not None:
        try:
            # 给 10 秒把当前这一批处理完；超时才强行取消。
            await asyncio.wait_for(outbox_task, timeout=10)
        except (TimeoutError, asyncio.CancelledError):
            outbox_task.cancel()

    # 退出前把缓冲区里的 Langfuse 事件刷出去，否则最后一批观测会丢。
    shutdown_langfuse()

    from kf_agent.infra.db import get_engine
    engine = get_engine()
    await engine.dispose()


def create_app() -> FastAPI:
    """创建并配置 FastAPI 应用。

    抽成工厂函数而不是模块级直接构造，是为了让测试可以创建多个互不干扰的应用实例。
    """
    app = FastAPI(
        title="kf-agent",
        description="AI customer service platform (Python rewrite of agent-desk)",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    # 日志最先初始化：后续任何模块的日志输出都走统一格式 + PII 脱敏。
    from kf_agent.infra.logging import setup_logging

    setup_logging()

    # 访客鉴权失败（/api/message、/api/conversation 等）统一转成
    # JsonResult 形态：HTTP 200 + errorCode=100401，与全站"状态码恒为 200、
    # 前端只看 errorCode"的约定一致。100401 不会触发员工端的清会话跳登录。
    from fastapi.responses import JSONResponse

    from kf_agent.api.visitor import VisitorUnauthorizedError
    from kf_agent.schemas.common import ErrorCode

    @app.exception_handler(VisitorUnauthorizedError)
    async def _visitor_unauthorized_handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(
            content={
                "success": False,
                "errorCode": ErrorCode.UNAUTHORIZED,
                "message": "Customer session required",
                "data": None,
            }
        )

    # 请求体校验失败（如消息超长）统一转成 JsonResult：HTTP 200 + 100001，
    # 避免 FastAPI 默认的 422 + detail 结构打穿前端"只看 errorCode"的约定。
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request, exc):  # noqa: ANN001, ANN202
        errors = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ())[-2:])}: {err.get('msg', '')}"
            for err in exc.errors()[:5]
        )
        return JSONResponse(
            content={
                "success": False,
                "errorCode": ErrorCode.INVALID_PARAM,
                "message": errors or "Invalid request",
                "data": None,
            }
        )

    # 中间件注册顺序是**自下而上**生效：最后注册的在最外层。
    # 因此按 安全头 → 鉴权 → 限流 → 跨域 的顺序注册：
    # 限流包住鉴权（被封禁的请求不必再做令牌校验），跨域包住两者
    # （拒绝响应浏览器才读得到），安全头贴着应用给每个响应补防护头。
    # 这个顺序写反过会导致未登录时前端只显示连接错误，完全无法引导用户去登录。
    from kf_agent.middleware.security_headers import SecurityHeadersMiddleware

    app.add_middleware(SecurityHeadersMiddleware)
    # 指标计数贴着应用（覆盖真实处理耗时），在安全头之下。
    from kf_agent.api.metrics import MetricsMiddleware

    app.add_middleware(MetricsMiddleware)
    app.add_middleware(DashboardAuthMiddleware)
    from kf_agent.middleware.rate_limit import RateLimitMiddleware

    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(CORSMiddleware)

    # Prometheus 抓取端点（默认关闭）。单独挂载，不进 api_router 的业务前缀。
    from kf_agent.api.metrics import router as metrics_router

    app.include_router(metrics_router)

    # 路由
    app.include_router(api_router)

    # 上传文件目录。``_save_upload`` 返回的 URL 形如 ``/uploads/<uuid>.<ext>``，
    # 素材选择器与富文本编辑器会把它直接塞进 ``<img src>``；
    # 没有这个挂载，所有上传预览都会 404。
    from kf_agent.api.message import UPLOAD_DIR

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")

    return app


app = create_app()
