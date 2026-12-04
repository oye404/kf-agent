"""共享限流计数器：Redis 固定窗口 + 进程内兜底。

设计取舍（与 ``tools/policy.py`` 的工具限流同款，但语义不同）：

- **固定窗口**：按 ``时间戳 // window`` 分桶，实现简单；跨窗口边界可能出现
  双倍突发，对客服系统的量级完全够用，不值得引入滑动窗口的复杂度。
- **Redis 故障不 fail-open**：工具限流选择"Redis 挂了就放行"是因为它保护的是
  成本；而 HTTP 限流保护的是公网入口，Redis 挂掉时**降级到进程内计数**
  （每副本独立，但仍然有限流），绝不退回完全放行。
- 计数器只做 ``incr + expire``，无阻塞点；内存兜底用普通 dict + 时间戳惰性过期。
"""

from __future__ import annotations

import time

_memory: dict[str, tuple[int, float]] = {}


async def hit(key: str, limit: int, window_s: int = 60) -> bool:
    """记录一次命中，返回本次是否仍在限额之内。

    ``limit <= 0`` 表示该规则关闭，永远放行。
    """
    if limit <= 0:
        return True
    bucket = int(time.time() // window_s)
    full_key = f"{key}:{bucket}"
    count = await incr_window(full_key, window_s)
    return count <= limit


async def incr_window(key: str, window_s: int) -> int:
    """窗口内自增并返回计数（供 ``hit`` 与登录锁定共用）。"""
    return await _incr(key, window_s)


async def read_window(key: str, window_s: int) -> int:
    """读取当前窗口内已有的计数（不自增）。"""
    bucket = int(time.time() // window_s)
    full_key = f"{key}:{bucket}"
    try:
        from kf_agent.infra.redis import get_redis

        value = await get_redis().get(full_key)
        return int(value) if value else 0
    except Exception:  # noqa: BLE001 - 与写入侧同源降级
        count, expires = _memory.get(full_key, (0, 0.0))
        if time.time() > expires:
            return 0
        return count


async def _incr(key: str, window_s: int) -> int:
    try:
        from kf_agent.infra.redis import get_redis

        value = await get_redis().incr(key)
        if value == 1:
            # 只在第一次自增时设 TTL，避免窗口内重复续期把过期时间推走。
            await get_redis().expire(key, window_s + 1)
        return int(value)
    except Exception:  # noqa: BLE001 - Redis 故障降级到进程内计数
        return _memory_incr(key, window_s)


def _memory_incr(key: str, window_s: int) -> int:
    now = time.time()
    count, expires = _memory.get(key, (0, 0.0))
    if now > expires:
        count = 0
        expires = now + window_s
    count += 1
    _memory[key] = (count, expires)
    # 顺手清理过期项，防止长期运行下字典无限增长。
    if len(_memory) > 4096:
        expired = [k for k, (_, exp) in _memory.items() if now > exp]
        for k in expired:
            _memory.pop(k, None)
    return count
