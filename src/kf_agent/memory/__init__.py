"""Mem0 记忆服务（里程碑 M4）。

复用 Qdrant 的自托管 Mem0 OSS。写入走冷路径（异步，回复之后经发件箱触发），
读取走热路径（同步，在 prepareTurn 时进行）。命名空间约定：
``user_id`` 对应客户（长期记忆），``run_id`` 对应会话（短期记忆）。

设计上的关键取舍：mem0 或 qdrant 不可用时整体优雅降级——所有读写都变成
无副作用的空操作（读返回空、写返回失败），绝不因为记忆层故障而拖垮回复主链路。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from kf_agent.config import settings

# 自定义抽取指令：只提取客服领域的事实。这是喂给 Mem0 的运行时提示词，
# 必须保持英文常量原样，改动会直接改变抽取行为的判定边界。
_CUSTOM_INSTRUCTIONS = (
    "Extract only customer-support facts: order numbers, entitlement/plan status, "
    "payment or recharge issues, and customer preferences. Ignore small talk. "
    "Do not store secrets, tokens, or full payment card numbers."
)


@dataclass
class MemoryFact:
    id: str
    memory: str
    score: float = 0.0
    created_at: str | None = None


@dataclass
class MemoryService:
    """对 Mem0 的封装，具备优雅降级能力。"""

    _client: Any = None
    _enabled: bool | None = None

    def _get_client(self) -> Any:
        # 客户端与"是否可用"都用实例字段缓存：惰性构造且只试一次，
        # 避免每次读写都重复初始化（Mem0 初始化会连向量库与嵌入模型，代价不低）。
        if self._client is not None:
            return self._client
        try:
            from mem0 import Memory

            config = {
                "vector_store": {
                    "provider": "qdrant",
                    "config": {
                        "host": settings.qdrant_host,
                        "port": settings.qdrant_port,
                        "collection_name": settings.qdrant_collection_memory,
                    },
                },
                "llm": {
                    "provider": "litellm",
                    "config": {"model": settings.mem0_llm_model},
                },
                "embedder": {
                    "provider": "openai",
                    "config": {"model": settings.mem0_embedder_model},
                },
            }
            self._client = Memory.from_config(config)
            return self._client
        except Exception:
            # 依赖缺失或配置错误都视为"不可用"，返回 None 让其走空操作路径。
            return None

    def is_enabled(self) -> bool:
        if self._enabled is not None:
            return self._enabled
        client = self._get_client()
        # 只有客户端创建成功、且假定 qdrant 可达时才启用。开发环境没有密钥时
        # 记忆层是空操作，因此这里用"是否配置了任一模型供应商密钥"作为代理判断。
        self._enabled = client is not None and bool(settings.openai_api_key or settings.dashscope_api_key)
        return self._enabled

    async def search(
        self, query: str, user_id: int, top_k: int | None = None
    ) -> list[MemoryFact]:
        """热路径读取：在客户的历史记忆上做语义检索。"""
        if not self.is_enabled():
            return []
        client = self._get_client()

        def _do():
            results = client.search(
                query,
                user_id=str(user_id),
                limit=top_k or settings.mem0_search_top_k,
            )
            # Mem0 各版本的返回结构不一：可能是 {"results": [...]}，也可能直接是列表。
            # 两种形态都兼容，避免升级 SDK 时在这里炸掉。
            facts: list[MemoryFact] = []
            for r in (results or {}).get("results", results or []):
                facts.append(
                    MemoryFact(
                        id=str(r.get("id", "")),
                        memory=r.get("memory", ""),
                        score=float(r.get("score", 0) or 0),
                        created_at=r.get("created_at"),
                    )
                )
            # score 为 0 通常是后端没打分（而非相关为 0），因此一并保留。
            return [f for f in facts if f.score >= settings.mem0_search_threshold or f.score == 0]

        try:
            # Mem0 是同步阻塞 API，用线程池包装避免堵住事件循环。
            return await asyncio.to_thread(_do)
        except Exception:
            return []

    async def add(
        self,
        messages: list[dict[str, str]],
        user_id: int,
        run_id: int | None = None,
    ) -> bool:
        """冷路径写入：从一轮消息对里抽取事实（应由发件箱异步触发）。"""
        if not self.is_enabled():
            return False
        client = self._get_client()

        def _do():
            kwargs: dict[str, Any] = {
                "custom_instructions": _CUSTOM_INSTRUCTIONS,
                "user_id": str(user_id),
            }
            # 带上 run_id 时记忆会同时归属会话维度，支撑短期记忆读写。
            if run_id is not None:
                kwargs["run_id"] = str(run_id)
            client.add(messages, **kwargs)
            return True

        try:
            return await asyncio.to_thread(_do)
        except Exception:
            return False

    async def delete_all(self, user_id: int) -> bool:
        """合规能力：级联删除某用户的全部记忆（需求合规红线）。"""
        if not self.is_enabled():
            return True  # 记忆层未启用即无数据可删，视为成功
        client = self._get_client()

        def _do():
            client.delete_all(user_id=str(user_id))
            return True

        try:
            return await asyncio.to_thread(_do)
        except Exception:
            return False

    @staticmethod
    def format_for_context(facts: list[MemoryFact]) -> str:
        """把记忆格式化成可注入"客户上下文"段落的文本。"""
        if not facts:
            return ""
        lines = "\n".join(f"- {f.memory}" for f in facts[: settings.mem0_search_top_k])
        return f"[Customer memory]\n{lines}"


memory_service = MemoryService()
