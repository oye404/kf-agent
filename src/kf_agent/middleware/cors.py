"""跨域（CORS）中间件，同时负责应答预检请求。

为什么在这里必须自己应答预检、而不能只做"给响应加头"的透传中间件：
前端跑在 :3000、接口在 :8000，且每个已登录请求都带 ``Authorization`` 头，
按规范这属于**非简单请求**，浏览器会先发一个 ``OPTIONS`` 预检。
若预检落到只声明了 GET/POST 的路由上，FastAPI 会返回 405，预检失败，
真正的请求根本发不出去。因此预检必须在这里直接回 200。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from kf_agent.config import settings

_ALLOW_METHODS = "GET, POST, PUT, DELETE, OPTIONS, PATCH"
_DEFAULT_ALLOW_HEADERS = (
    "Authorization, Content-Type, X-Channel-Id, X-Request-Id, X-Access-Token, Accept, Origin"
)


def _allowed_origins() -> list[str]:
    """CORS 白名单；空列表表示反射任意 Origin（默认，访客组件嵌入兼容）。"""
    return [
        part.strip().rstrip("/")
        for part in (settings.cors_allowed_origins or "").split(",")
        if part.strip()
    ]


class CORSMiddleware(BaseHTTPMiddleware):
    """带预检应答能力的跨域中间件。"""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # 配置了白名单时只放行名单内的 Origin；未配置则回显请求方 Origin
        # （而不是写死 ``*``），这样才能与携带凭证的请求共存。
        raw_origin = request.headers.get("origin") or ""
        allowed = _allowed_origins()
        if raw_origin and allowed and raw_origin.rstrip("/") not in allowed:
            # 白名单外的 Origin：不加任何 CORS 头。预检直接 403，
            # 实际请求浏览器会拦截跨域读取。
            if request.method == "OPTIONS" and request.headers.get(
                "access-control-request-method"
            ):
                return Response(status_code=403)
            response = await call_next(request)
            response.headers["Vary"] = "Origin"
            return response

        origin = raw_origin or "*"
        requested_headers = request.headers.get("access-control-request-headers")

        if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
            # 预检：直接把前端声明的头原样回显，避免前端新增自定义头后还要改后端。
            return Response(
                status_code=200,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": _ALLOW_METHODS,
                    "Access-Control-Allow-Headers": requested_headers or _DEFAULT_ALLOW_HEADERS,
                    # 预检结果缓存 10 分钟，减少重复预检带来的额外往返。
                    "Access-Control-Max-Age": "600",
                    "Vary": "Origin, Access-Control-Request-Headers",
                },
            )

        response = await call_next(request)
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = _ALLOW_METHODS
        response.headers["Access-Control-Allow-Headers"] = _DEFAULT_ALLOW_HEADERS
        # 必须声明 Vary: Origin，否则中间缓存会把 A 站点的响应喂给 B 站点。
        response.headers["Vary"] = "Origin"
        return response
