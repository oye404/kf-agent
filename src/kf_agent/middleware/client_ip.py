"""客户端真实 IP 解析：受信代理感知。

``X-Forwarded-For`` 可以被客户端随意伪造，直接取第一段等于把限流与登录
防护的钥匙交给攻击者（换一个头就换一个"IP"，锁定永不生效）。正确做法：

- **默认直连**：取 socket 对端地址。本地开发与"无反代直跑"场景下这就是真实 IP。
- **配置了 ``KF_AGENT_TRUSTED_PROXIES``**（逗号分隔的 CIDR 列表，如
  ``10.0.0.0/8,173.245.48.0/20``）才从 ``X-Forwarded-For`` 取值：从最右一跳
  向左走，跳过所有受信代理，取第一个非受信地址——这是标准的反向代理解析法，
  攻击者伪造的左侧段会被忽略。
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache

from kf_agent.config import settings


@lru_cache(maxsize=1)
def _trusted_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    networks: tuple = ()
    for part in (settings.trusted_proxies or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            networks += (ipaddress.ip_network(part, strict=False),)
        except ValueError:
            continue  # 配置写错时忽略该段，而不是让整个服务起不来
    return networks


def _is_trusted(ip: str) -> bool:
    networks = _trusted_networks()
    if not networks:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in network for network in networks)


def client_ip_from_scope(scope) -> str:  # noqa: ANN001 - ASGI scope
    """从 ASGI scope 解析客户端 IP（供 ASGI 中间件使用）。"""
    client = scope.get("client")
    peer = str(client[0]) if client else ""

    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in scope.get("headers", [])
    }
    forwarded = headers.get("x-forwarded-for", "")
    if not forwarded or not _trusted_networks():
        return peer[:64]

    # XFF 形如 "client, proxy1, proxy2"。从最右往左跳过受信代理，
    # 第一个非受信地址即客户端真实 IP；受信代理链右侧的伪造段被忽略。
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
    for hop in reversed(hops):
        if not _is_trusted(hop):
            return hop[:64]
    return peer[:64]


def client_ip_from_request(request) -> str:  # noqa: ANN001 - Starlette Request
    """Starlette Request 版本，供路由处理器使用。"""
    scope = dict(request.scope)
    headers = [
        (key.lower(), value)
        for key, value in request.headers.raw
    ]
    scope["headers"] = headers
    return client_ip_from_scope(scope)
