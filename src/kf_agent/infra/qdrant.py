"""Qdrant 向量数据库客户端。

用于知识库的向量检索：文档切块后写入 Qdrant，检索时按语义相似度召回。
客户端按进程复用，避免每次检索都重新建连。
"""

from __future__ import annotations

from qdrant_client import AsyncQdrantClient

from kf_agent.config import settings

_client: AsyncQdrantClient | None = None


def get_qdrant_client() -> AsyncQdrantClient:
    """返回全局 Qdrant 异步客户端（惰性创建一次）。"""
    global _client
    if _client is None:
        _client = AsyncQdrantClient(
            host=settings.qdrant_host,
            port=settings.qdrant_port,
            api_key=settings.qdrant_api_key,
        )
    return _client
