"""进行中轮次的登记表，服务于"人工抢接"中断。

一次回复可能要跑好几秒（模型推理 + 工具调用）。如果员工在这期间接手会话，
必须让正在跑的这一轮停下来——否则客户会先收到人工的答复，紧接着又收到一条
机器人补发的内容，体验非常割裂。

实现上是"一会话一轮次"的登记：同一会话开始新一轮时，把上一轮标记为作废。

**已知限制**：登记表在进程内存里，只适用于单进程部署。多副本场景下取消信号
必须改走 Redis 广播——但接口形状不需要改（见 ``api.ws`` 里同样的取舍）。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field


@dataclass
class TurnToken:
    """一轮对话的取消凭证。图在每步之间轮询它，决定是否继续。"""

    conversation_id: int
    message_id: int
    started_at: float = field(default_factory=time.monotonic)
    reason: str = ""   # 取消原因：human_takeover / superseded / interrupted
    _event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    def cancel(self, reason: str = "interrupted") -> None:
        """置为已取消。重复取消时保留第一次的原因，不覆盖。"""
        if not self._event.is_set():
            self.reason = reason
            self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> bool:
        """返回 True 表示必须停止。读取 Event 是纯内存操作，可以在每步之间随便调。"""
        return self._event.is_set()


class TurnRegistry:
    """每个会话至多一个活跃轮次；开新一轮会自动作废旧的。

    用锁保护的是字典的"读-改-写"序列，避免两个并发请求同时通过检查、
    各自启动一轮模型生成。
    """

    def __init__(self) -> None:
        self._active: dict[int, TurnToken] = {}
        self._lock = asyncio.Lock()

    async def begin(self, conversation_id: int, message_id: int) -> TurnToken:
        """登记一轮新对话，并把同一会话中尚未结束的上一轮作废。"""
        token = TurnToken(conversation_id=conversation_id, message_id=message_id)
        async with self._lock:
            previous = self._active.get(conversation_id)
            if previous is not None and not previous.cancelled:
                # 客户连发消息时，只有最后一条该被回答。
                # 不作废旧轮次的话，两次生成会并发跑完并各自落库一条回复。
                previous.cancel("superseded")
            self._active[conversation_id] = token
        return token

    async def finish(self, token: TurnToken) -> None:
        """轮次正常结束，从登记表摘除。

        只在自己仍是"当前轮次"时才摘除：如果期间已经被新一轮顶替，
        这里就不该把别人的登记删掉。
        """
        async with self._lock:
            if self._active.get(token.conversation_id) is token:
                self._active.pop(token.conversation_id, None)

    async def cancel(self, conversation_id: int, reason: str = "human_takeover") -> bool:
        """按会话取消当前轮次，返回是否真的取消了（没有活跃轮次时为 False）。"""
        async with self._lock:
            token = self._active.get(conversation_id)
        if token is None or token.cancelled:
            return False
        token.cancel(reason)
        return True

    def active(self, conversation_id: int) -> TurnToken | None:
        return self._active.get(conversation_id)

    def clear(self) -> None:
        """清空登记表，主要给测试用。"""
        self._active.clear()


#: 进程级单例，消息处理管道与调度接口共用这一份。
turns = TurnRegistry()


__all__ = ["TurnRegistry", "TurnToken", "turns"]
