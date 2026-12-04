"""安全响应头中间件：给所有 HTTP 响应补齐基础防护头。

覆盖面与取舍：

- ``X-Content-Type-Options: nosniff``：无条件加。``/uploads`` 是公开静态目录，
  没有它，攻击者上传的 ``.txt``（内容是 HTML/JS）可能被浏览器嗅探执行。
- ``Referrer-Policy: no-referrer``：无条件加，防 URL 里的令牌/工单号外泄。
- 框架嵌入策略（``security_frame_policy``）：默认 ``allow-all`` 保持访客聊天页
  （``/support/chat``）可被任意客户站点 iframe 嵌入——这是产品的分发方式；
  运营侧可收紧为 ``sameorigin`` 或祖先白名单，会同步产出
  ``X-Frame-Options`` / ``CSP frame-ancestors``。
- HSTS 仅在 ``security_hsts_enabled``（真有 TLS 终止）时加。
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders

from kf_agent.config import settings


class SecurityHeadersMiddleware:
    """原生 ASGI 中间件，只在响应开始时补头，不介入业务。"""

    def __init__(self, app) -> None:  # noqa: ANN001 - ASGI 约定
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:  # noqa: ANN001
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"

                policy = (settings.security_frame_policy or "allow-all").strip().lower()
                if policy == "sameorigin":
                    headers["X-Frame-Options"] = "SAMEORIGIN"
                    headers["Content-Security-Policy"] = "frame-ancestors 'self'"
                elif policy and policy != "allow-all":
                    ancestors = " ".join(
                        part.strip() for part in settings.security_frame_policy.split(",") if part.strip()
                    )
                    headers["Content-Security-Policy"] = f"frame-ancestors {ancestors}"
                else:
                    headers["Content-Security-Policy"] = "frame-ancestors *"

                if settings.security_hsts_enabled:
                    headers["Strict-Transport-Security"] = (
                        "max-age=31536000; includeSubDomains"
                    )
            await send(message)

        await self.app(scope, receive, send_with_headers)
