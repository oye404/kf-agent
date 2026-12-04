"""模型与工具调用的熔断器（对应里程碑 M3，需求 P-7 的容错要素）。

状态机：

    关闭（CLOSED） --连续失败达到阈值--> 打开（OPEN）
    打开（OPEN）   --等待冷却时间结束--> 半开（HALF_OPEN，放行一次试探）
    半开（HALF_OPEN） --试探成功--> 关闭；--试探失败--> 重新打开

存在的意义有两层：一是防止下游故障时被无意义的快速重试打穿，二是
在模型质量已经不可靠时及时止损，把客户交给人工而不是让模型继续胡说。

作用域是"单轮对话"，不是全局——所以这里不需要锁：每个请求自己的熔断器
只在自己的事件循环里被读写，天然串行。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum


class BreakerState(str, Enum):
    CLOSED = "closed"        # 正常放行
    OPEN = "open"            # 熔断中，全部拒绝
    HALF_OPEN = "half_open"  # 试探期，只放行一次


class CircuitOpenError(Exception):
    """熔断打开期间仍尝试调用时抛出。"""


@dataclass
class CircuitBreaker:
    """熔断器。

    之所以敢不做加锁，是因为实例的生命周期被限制在单轮对话内，
    同一时刻只可能被一个协程读写。
    """

    failure_threshold: int = 3      # 连续失败多少次跳闸
    reset_timeout_s: int = 60       # 跳闸后冷却多久才允许试探
    state: BreakerState = BreakerState.CLOSED
    failure_count: int = 0
    last_failure_time: float = field(default_factory=time.monotonic)
    half_open_in_flight: bool = False  # 半开状态下是否已有一次试探在飞

    def allow(self) -> bool:
        """判断本次调用是否放行，并在冷却结束时把 OPEN 推进到 HALF_OPEN。"""
        if self.state == BreakerState.CLOSED:
            return True
        if self.state == BreakerState.OPEN:
            elapsed = time.monotonic() - self.last_failure_time
            if elapsed >= self.reset_timeout_s:
                self.state = BreakerState.HALF_OPEN
                # 本次 allow() 调用本身就算一次试探，占住名额，
                # 避免冷却刚结束就被多个并发请求同时打进来。
                self.half_open_in_flight = True
                return True
            return False
        # 半开状态：只放行一次试探，其余请求继续拒绝
        if self.half_open_in_flight:
            return False
        self.half_open_in_flight = True
        return True

    def check(self) -> None:
        """不允许调用时直接抛异常，供调用方用 try/except 短路。"""
        if not self.allow():
            raise CircuitOpenError("Circuit breaker is open")

    def record_success(self) -> None:
        """记录一次成功：无论此前处于什么状态，一律恢复关闭并清零失败计数。"""
        self.state = BreakerState.CLOSED
        self.failure_count = 0
        self.half_open_in_flight = False

    def record_failure(self) -> None:
        """记录一次失败，必要时跳闸。"""
        self.last_failure_time = time.monotonic()
        self.half_open_in_flight = False
        # 试探失败说明下游仍未恢复，直接重新打开，不再累积计数。
        if self.state == BreakerState.HALF_OPEN:
            self.state = BreakerState.OPEN
            return
        self.failure_count += 1
        if self.failure_count >= self.failure_threshold:
            self.state = BreakerState.OPEN

    @property
    def is_open(self) -> bool:
        return self.state == BreakerState.OPEN
