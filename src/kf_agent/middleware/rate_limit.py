"""HTTP 限流中间件：保护公网入口免遭滥用与成本攻击。

覆盖三类热路径 + 一条全局兜底（路径均为前缀匹配）：

======================================  ============================  =====================
路径前缀                                限制（次/分钟，可配）          计数身份
======================================  ============================  =====================
``/api/auth/login``                     ``rate_limit_login_*``        客户端 IP
``/api/customer/session_exchange``      ``rate_limit_session_*``      客户端 IP
``/api/support/ai-customer-service``    同上（访客令牌签发同源风险）   客户端 IP
``/api/message/`` 等其余 ``/api/*``     ``rate_limit_default_*``      Bearer 令牌哈希，无则 IP
======================================  ============================  =====================

限流拒绝返回全站统一的 ``JsonResult``（HTTP 200 + ``errorCode=100429``），
前端只看到一条"请求过于频繁"的业务错误，不会停在白页。
"""

from __future__ import annotations

import hashlib
import json

from kf_agent.config import settings
from kf_agent.infra.rate_limit import hit
from kf_agent.middleware.client_ip import client_ip_from_scope
from kf_agent.schemas.common import ErrorCode

EXEMPT_PREFIXES = ("/api/health", "/uploads")

# (前缀, 配置项名) 按顺序取第一个命中的规则；None 表示走全局兜底。
_LOGIN_RULES: tuple[tuple[str, str], ...] = (
    ("/api/auth/login", "rate_limit_login_per_minute"),
    ("/api/customer/session_exchange", "rate_limit_session_exchange_per_minute"),
    ("/api/support/ai-customer-service", "rate_limit_session_exchange_per_minute"),
)


class RateLimitMiddleware:
    """原生 ASGI 中间件，挂在鉴权之外（先限流后鉴权，省得被封禁的请求还查库）。"""

    def __init__(self, app) -> None:  # noqa: ANN001 - ASGI 约定
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] != "http" or not settings.rate_limit_enabled:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path.startswith(EXEMPT_PREFIXES):
            await self.app(scope, receive, send)
            return

        limit, bucket = self._rule_for(path)
        if limit <= 0:
            await self.app(scope, receive, send)
            return

        identity = self._identity(scope)
        allowed = await hit(f"rl:{bucket}:{identity}", limit, 60)
        if allowed:
            await self.app(scope, receive, send)
            return
        await self._reject(send, bucket)

    @staticmethod
    def _rule_for(path: str) -> tuple[int, str]:
        for prefix, setting_name in _LOGIN_RULES:
            if path.startswith(prefix):
                return getattr(settings, setting_name), prefix.strip("/").replace("/", "-")
        if path.startswith("/api"):
            return settings.rate_limit_default_per_minute, "api"
        return 0, ""

    @staticmethod
    def _identity(scope) -> str:  # noqa: ANN001
        """计数身份：优先 Bearer 令牌哈希（按调用方而非 IP 限流），否则用 IP。

        令牌做哈希而不是原文，避免限流计数器本身变成一份令牌泄露面。
        """
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        authorization = headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            token = authorization.split(" ", 1)[1].strip()
            if token:
                digest = hashlib.sha256(token.encode()).hexdigest()[:24]
                return f"t:{digest}"
        return f"ip:{client_ip_from_scope(scope)}"

    @staticmethod
    async def _reject(send, bucket: str) -> None:  # noqa: ANN001
        body = json.dumps(
            {
                "success": False,
                "errorCode": ErrorCode.RATE_LIMITED,
                "message": "Too many requests, please retry later",
                "data": {"bucket": bucket},
            },
            ensure_ascii=False,
        ).encode()
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"retry-after", b"60"),
        ]
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})
