"""Redis 客户端，供任务队列（arq）与缓存使用。

连接池是进程级单例：每次调用都新建客户端会不断堆积连接，
在异步场景下很快就能把 Redis 的连接数上限耗尽。
"""

from __future__ import annotations

import redis.asyncio as redis

from kf_agent.config import settings

_pool: redis.ConnectionPool | None = None


def get_redis() -> redis.Redis:
    """返回复用同一连接池的 Redis 客户端。

    ``decode_responses=True`` 让返回值直接是字符串而不是字节，
    省去调用点到处做 ``.decode()``。代价是不能存二进制值——
    本项目只用于限流计数与幂等缓存，都是文本。
    """
    global _pool
    if _pool is None:
        _pool = redis.ConnectionPool.from_url(settings.redis_url, decode_responses=True)
    return redis.Redis(connection_pool=_pool)
