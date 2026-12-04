"""知识包：对外暴露检索与入库入口。

上层（智能体、管理接口）只依赖这里的几个函数，不直接接触 Qdrant 或分块实现，
这样替换检索后端时改动面被限制在本包内部。
"""

from kf_agent.knowledge.service import (
    chunk_text,
    ingest_document,
    rebuild_index,
    retrieve_for_agent,
    search,
)

__all__ = [
    "chunk_text",
    "ingest_document",
    "rebuild_index",
    "retrieve_for_agent",
    "search",
]
