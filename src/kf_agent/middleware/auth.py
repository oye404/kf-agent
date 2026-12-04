"""后台管理端鉴权中间件。

对齐 agent-desk 的 ``middleware.AuthMiddleware``：整组 ``/api/dashboard`` 路由
都受它保护，每个请求必须带有效的会话令牌，且主体必须是**员工**——
客户令牌不能当员工令牌用。

两个刻意的设计决定：

1. **鉴权失败返回 HTTP 200**，body 里带 ``success=false`` 与 ``errorCode``。
   这是 agent-desk 的 ``web.JsonError`` 约定，前端依赖它：``web/lib/http.ts``
   从不看状态码判断鉴权，而是看 ``errorCode`` 是否为 3000/3002 再清理本地会话。
   如果这里改成返回 401，前端会停在白页而不会跳到登录页。

2. **用原生 ASGI 中间件而不是 ``BaseHTTPMiddleware``**，这样也能覆盖
   ``/api/ws/dashboard``。WebSocket 握手不走纯 HTTP 中间件，
   用 HTTP 中间件会导致实时通道完全没有鉴权——这是一条很容易被忽略的越权口子。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from kf_agent.config import settings
from kf_agent.schemas.common import ErrorCode

Scope = dict[str, Any]
Send = Callable[[dict[str, Any]], Awaitable[None]]

#: 需要员工会话的路径前缀（对应 agent-desk 的 dashboardGroup）。
GUARDED_PREFIXES: tuple[str, ...] = ("/api/dashboard", "/api/ws/dashboard")


def _header(scope: Scope, name: bytes) -> str:
    """从 ASGI scope 里取请求头（键名大小写不敏感）。"""
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            # ASGI 规定头部按 latin-1 传输，这里按其原始编码解回。
            return value.decode("latin-1")
    return ""


def _cookie(scope: Scope, name: str) -> str:
    """从 Cookie 头里取指定键的值。"""
    raw = _header(scope, b"cookie")
    if not raw:
        return ""
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return ""


def extract_token(scope: Scope) -> str:
    """按优先级取出会话令牌：Authorization 头 → 查询参数 → Cookie。

    为什么必须接受查询参数：WebSocket 客户端无法自定义请求头，只能把令牌放进 URL；
    导出/下载链接也是同样的限制。所以 ``?accessToken=`` 是必要的逃生通道
    （代价是令牌可能落进访问日志，因此仅在无法设置请求头的通道上使用）。
    """
    auth = _header(scope, b"authorization")
    if auth[:7].lower() == "bearer ":
        token = auth[7:].strip()
        if token:
            return token

    query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
    for key in ("accessToken", "access_token"):
        values = query.get(key)
        if values and values[0].strip():
            return values[0].strip()

    return _cookie(scope, "accessToken") or _cookie(scope, "access_token")


def _is_guarded(path: str) -> bool:
    """判断路径是否落在受保护前缀下。

    按路径段匹配而不是朴素字符串前缀：否则 ``/api/dashboard-evil`` 会被误判为受保护，
    或者反过来 ``/api/dashboardX`` 绕过保护。
    """
    return any(path == prefix or path.startswith(prefix + "/") for prefix in GUARDED_PREFIXES)


async def authenticate(token: str) -> tuple[dict[str, Any] | None, int, str]:
    """用令牌解析出请求主体，返回（主体, 错误码, 提示语）。

    校验链条：解码令牌 -> 会话是否仍有效（可被登出作废）-> 查用户 ->
    账号状态 -> 是否员工 -> 加载角色与权限。
    """
    if not token:
        return None, ErrorCode.AUTH_UNAUTHORIZED, "登录已过期，请重新登录"

    from kf_agent.auth import AuthService, decode_access_token
    from kf_agent.infra.db import get_session_factory
    from kf_agent.models.user import User

    payload = decode_access_token(token)
    if not payload or not payload.get("user_id"):
        return None, ErrorCode.AUTH_INVALID_TOKEN, "登录凭证无效，请重新登录"

    # ``sid`` 是会话 id，由 ``AuthService.login`` 签发。
    # 没有该字段的令牌（测试用、早期外部集成）仍然放行：
    # 它们签发于会话机制存在之前，本来也无法被吊销。
    sid = str(payload.get("sid") or "")

    factory = get_session_factory()
    async with factory() as session:
        # 有 sid 就必须校验会话仍活跃，否则用户登出后旧令牌照样能用。
        if sid and not await AuthService(session).session_active(sid):
            return None, ErrorCode.AUTH_UNAUTHORIZED, "登录已失效，请重新登录"
        user = await session.get(User, int(payload["user_id"]))
        if user is None or user.status != 0:
            return None, ErrorCode.AUTH_INVALID_ACCOUNT, "账号不存在或已停用"
        if (user.user_type or "") != "employee":
            # 有效会话但不是员工，对应 agent-desk 的 3001 错误码。
            return None, ErrorCode.AUTH_FORBIDDEN, "该账号无后台访问权限"

        roles, permissions = await AuthService(session).load_user_scope(user)
        principal = {
            "userId": user.id,
            "username": user.username,
            "nickname": user.nickname,
            "userType": user.user_type,
            "roles": roles,
            "permissions": permissions,
            "sessionKey": sid,
        }
    return principal, ErrorCode.OK, ""


async def _reject_http(send: Send, code: int, message: str) -> None:
    """按前端约定返回鉴权失败（HTTP 200 + 业务错误码）。"""
    body = json.dumps(
        {"success": False, "errorCode": code, "message": message, "data": None},
        ensure_ascii=False,
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class DashboardAuthMiddleware:
    """在后台路由上强制校验员工会话的 ASGI 中间件。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Any, send: Send) -> None:
        kind = scope.get("type")
        # 只处理 HTTP 与 WebSocket；lifespan 等其他类型直接放行。
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        # 鉴权开关关闭（如单机演示）或路径不受保护时直接放行。
        if not settings.dashboard_auth_enabled or not _is_guarded(path):
            await self.app(scope, receive, send)
            return

        if kind == "http" and scope.get("method") == "OPTIONS":
            # 跨域预检请求永远不带凭证，必须放行，否则浏览器连登录请求都发不出去。
            await self.app(scope, receive, send)
            return

        # 加 10 秒超时：鉴权要查库，数据库卡住时不能让请求无限挂起。
        principal, code, message = await asyncio.wait_for(
            authenticate(extract_token(scope)), timeout=10.0
        )
        if principal is None:
            if kind == "websocket":
                # 4401 是自定义关闭码，前端据此判断"未登录"而不是"服务异常"。
                await send({"type": "websocket.close", "code": 4401, "reason": message})
            else:
                await _reject_http(send, code, message)
            return

        # 把主体挂到 scope["state"]，路由通过 ``request.state.auth`` 读取。
        state = scope.setdefault("state", {})
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["auth"] = principal

        if kind == "http":
            # 权限目录校验（agent-desk 在 dashboard 分组上也挂了同样的检查）。
            # 未登记在权限目录中的接口默认放行，避免新增接口因漏登记被锁死。
            from kf_agent.auth.rbac import is_allowed

            allowed, code = is_allowed(principal, scope.get("method", ""), path)
            if not allowed:
                await _reject_http(send, ErrorCode.AUTH_FORBIDDEN, "无权限访问该接口")
                return

        await self.app(scope, receive, send)


def get_principal(request: Any) -> dict[str, Any] | None:
    """供 FastAPI 路由读取中间件解析出的请求主体。"""
    return getattr(request.state, "auth", None) if request is not None else None
