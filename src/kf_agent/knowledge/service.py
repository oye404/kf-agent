"""知识检索与文档入库。

本模块同时承担两条检索路径，运行时择一使用：

1. **向量检索** —— 用 LiteLLM/OpenAI 兼容的向量模型把查询编码成向量，再带
   kb/org 过滤条件去 Qdrant 的 ``knowledge_chunks`` 集合里做近邻搜索。
2. **词法兜底** —— 没有向量密钥、或 Qdrant 不可用时，退化为对 ``t_knowledge_chunk``
   的 SQL 关键词查询。这样只有一台装好 Postgres 的笔记本也能跑通 RAG，
   本地开发与 CI 不必强依赖外部向量服务。

入库侧负责切分文档、写入 ``t_knowledge_chunk`` 行、尽力生成向量并 upsert。
结果记录在文档的 ``index_status`` / ``index_error`` 上，看板据此展示索引进度。

设计约束：检索链路任何一环失败都必须降级而不是抛错——客服回复的可用性优先于
检索质量的完整性。相应地，降级路径会留下日志与检索记录，便于事后定位。
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, or_, select

from kf_agent.config import settings
from kf_agent.models.knowledge import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeFaq,
)

logger = logging.getLogger(__name__)

_COLLECTION = settings.qdrant_collection_knowledge
# 进程级的向量维度缓存与"永久关闭"开关：一旦确认向量服务不可用，同进程内
# 后续调用直接走词法路径，避免每次请求都重复超时等待。
_embedding_dim: int | None = None
_embedding_disabled = False


# ------------------------------------------------------------------------ 切分
def chunk_text(text: str, target_chars: int = 500, overlap: int = 60) -> list[str]:
    """按段落边界把文本切成约 ``target_chars`` 字符的块。

    优先整段保留语义；单段超长时才硬切，并让相邻块重叠 ``overlap`` 个字符，
    以免关键句落在切口上被割断。末尾丢弃碎块（不足 10 字符），它们几乎没有
    检索价值，反而会稀释重排得分。
    """
    text = (text or "").strip()
    if not text:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paragraphs:
        paragraphs = [text]
    chunks: list[str] = []
    buffer = ""
    for para in paragraphs:
        while len(para) > target_chars:
            head, para = para[:target_chars], para[target_chars - overlap :]
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(head)
        if len(buffer) + len(para) + 1 <= target_chars:
            buffer = f"{buffer}\n{para}".strip()
        else:
            chunks.append(buffer)
            buffer = para
    if buffer:
        chunks.append(buffer)
    return [c for c in chunks if len(c) >= 10]


def _hash(text: str) -> str:
    """计算内容指纹，用于判断文档是否变更、避免无谓重建索引。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------- 向量化
async def aembed(texts: list[str]) -> list[list[float]] | None:
    """通过 LiteLLM 批量生成向量；向量服务不可用时返回 None。

    失败即熔断：任一异常都把进程级开关置为禁用，此后直接返回 None。
    向量服务多依赖外部网络，逐次重试只会拖慢每一次检索，宁可整段降级为词法检索。
    """
    global _embedding_dim, _embedding_disabled
    if _embedding_disabled or not texts:
        return None
    try:
        import litellm

        kwargs: dict[str, Any] = {
            "model": settings.mem0_embedder_model,
            "input": texts,
        }
        if settings.openai_api_key:
            kwargs["api_key"] = settings.openai_api_key
        if settings.openai_api_base:
            kwargs["api_base"] = settings.openai_api_base
        response = await litellm.aembedding(**kwargs)
        vectors = [item["embedding"] for item in response.data]
        if vectors:
            _embedding_dim = len(vectors[0])
        return vectors
    except Exception as exc:  # noqa: BLE001 - 降级为词法检索
        logger.info("embedding unavailable, using lexical search: %s", exc)
        _embedding_disabled = True
        return None


# ----------------------------------------------------------------------- 向量库
async def _qdrant():
    """取一个可用的 Qdrant 客户端；连不上返回 None，由调用方决定降级。"""
    try:
        from kf_agent.infra.qdrant import get_qdrant_client

        client = get_qdrant_client()
        await client.get_collections()
        return client
    except Exception:  # noqa: BLE001
        return None


async def _ensure_collection(client, dim: int) -> None:
    """集合不存在时按向量维度创建（余弦距离）。

    维度过期会导致 upsert 失败，因此创建只在首次发生；换模型的场景需要手工清库，
    这里刻意不做自动重建——自动删集合的风险远大于收益。
    """
    from qdrant_client.models import Distance, VectorParams

    exists = await client.collection_exists(_COLLECTION)
    if not exists:
        await client.create_collection(
            collection_name=_COLLECTION,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )


# ------------------------------------------------------------------------ 入库
async def ingest_document(
    session,
    document: KnowledgeDocument,
    *,
    knowledge_base: KnowledgeBase | None = None,
) -> dict[str, Any]:
    """切分并索引一篇文档，幂等（先删旧块再重建）。

    幂等靠"删除该文档全部旧块后再插入"实现，因此重复入库不会产生重复证据，
    但代价是块 id 会变——外部若缓存过块 id 需要自行失效。
    """
    now = datetime.utcnow()
    chunks = chunk_text(
        document.content,
        target_chars=(knowledge_base.chunk_target_tokens if knowledge_base else 500),
        overlap=(knowledge_base.chunk_overlap_tokens if knowledge_base else 60),
    )
    await session.execute(
        delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    )
    rows: list[KnowledgeChunk] = []
    for idx, text in enumerate(chunks):
        rows.append(
            KnowledgeChunk(
                knowledge_base_id=document.knowledge_base_id,
                document_id=document.id,
                chunk_no=idx,
                title=document.title,
                content=text,
                content_hash=_hash(text),
                char_count=len(text),
                token_count=max(len(text) // 4, 1),
                chunk_type="text",
                provider="litellm" if settings.openai_api_key else "lexical",
                status=1,
                vector_id="",
                created_at=now,
                updated_at=now,
            )
        )
    session.add_all(rows)
    # 先 flush 拿到自增主键，向量 id 依赖块 id 派生。
    await session.flush()

    vectors = await aembed([r.content for r in rows]) if rows else None
    embedded = 0
    if vectors:
        client = await _qdrant()
        if client is not None:
            try:
                from qdrant_client.models import PointStruct

                await _ensure_collection(client, len(vectors[0]))
                points = []
                for row, vector in zip(rows, vectors):
                    # 向量 id 由块 id 做 uuid5 派生，天然幂等：同一条块重算得到同一 id，
                    # 重复 upsert 只是覆盖而不是新增。
                    row.vector_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"chunk:{row.id}"))
                    points.append(
                        PointStruct(
                            id=row.vector_id,
                            vector=vector,
                            payload={
                                "chunk_id": row.id,
                                "document_id": document.id,
                                "knowledge_base_id": row.knowledge_base_id,
                                "title": row.title,
                                "text": row.content,
                            },
                        )
                    )
                await client.upsert(collection_name=_COLLECTION, points=points, wait=True)
                embedded = len(points)
            except Exception as exc:  # noqa: BLE001
                # 向量写入失败不回滚已落库的块：检索仍可走词法路径，
                # 只是少了语义召回。宁可半残可用，也不要整篇文档入库失败。
                logger.warning("qdrant upsert failed, chunks stay lexical-only: %s", exc)

    document.index_status = "indexed" if rows else "empty"
    document.indexed_at = now
    document.index_error = None
    document.content_hash = _hash(document.content or "")
    await session.flush()
    return {
        "documentId": document.id,
        "chunks": len(rows),
        "vectors": embedded,
        "mode": "vector" if embedded else "lexical",
    }


async def rebuild_index(session, knowledge_base_id: int | None = None) -> dict[str, Any]:
    """重建单个知识库（或全部知识库）的块行与向量。

    不传知识库时遍历所有库，供后台"全量重建"使用。FAQ 现在已是独立实体，
    但它仍有镜像块参与检索，所以重建必须同步刷新（P2-6），
    否则 FAQ 的启用/停用切换不会反映到检索结果里。
    """
    kb_ids: list[int] = []
    if knowledge_base_id:
        kb_ids = [knowledge_base_id]
    else:
        kb_ids = list(
            (await session.execute(select(KnowledgeBase.id))).scalars().all()
        )

    docs = (
        (
            await session.execute(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.knowledge_base_id.in_(kb_ids or [-1])
                )
            )
        )
        .scalars()
        .all()
    )
    total_chunks = total_vectors = 0
    for doc in docs:
        kb = await session.get(KnowledgeBase, doc.knowledge_base_id)
        result = await ingest_document(session, doc, knowledge_base=kb)
        total_chunks += result["chunks"]
        total_vectors += result["vectors"]

    from kf_agent.knowledge.faq import sync_faq_chunk

    faqs = (
        await session.execute(
            select(KnowledgeFaq).where(KnowledgeFaq.knowledge_base_id.in_(kb_ids or [-1]))
        )
    ).scalars().all()
    for faq in faqs:
        await sync_faq_chunk(session, faq)
    return {
        "knowledgeBaseId": knowledge_base_id,
        "documents": len(docs),
        "faqs": len(faqs),
        "chunks": total_chunks,
        "vectors": total_vectors,
        "mode": "vector" if total_vectors else "lexical",
    }


# ------------------------------------------------------------------------ 检索
def _keywords(query: str) -> list[str]:
    """从查询里抽出词法检索用的关键词。

    中文没有空格分词，这里用"整词 + 二元字组（bigram）"的组合近似分词：
    bigram 让"退款流程"这类连续中文也能命中子串，弥补 SQL LIKE 无法分词的短板。
    关键词总数截断到 12 个，防止长句拼出巨大的 OR 条件把查询拖垮。
    """
    tokens = [t for t in re.split(r"[\s,，。！？、;；:：()（）]+", query or "") if len(t) >= 2]
    if not tokens:
        tokens = [query.strip()] if query and query.strip() else []
    bigrams: list[str] = []
    for token in tokens:
        if re.search(r"[\u4e00-\u9fff]", token):
            bigrams.extend(token[i : i + 2] for i in range(len(token) - 1))
    return list(dict.fromkeys(tokens + bigrams))[:12]


async def search(
    session,
    query: str,
    *,
    knowledge_base_ids: list[int] | None = None,
    top_k: int = 5,
    min_score: float = 0.0,
    rerank_limit: int | None = None,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """检索证据块：优先向量，失败退词法。

    当知识库开启重排（``default_rerank_limit > 0``）时，先扩大候选池再重排，
    最后才截断到最终条数；``trace`` 会记录是哪个后端产出了这个排序结果，
    供上层观测与检索日志落库。
    """
    query = (query or "").strip()
    if not query:
        return []

    # 未显式指定时，从知识库配置里取重排上限（0 表示不重排）。
    if rerank_limit is None:
        rerank_limit = await _kb_rerank_limit(session, knowledge_base_ids or [])
    rerank_enabled = rerank_limit > 0
    # 重排需要更多候选才有比较空间，否则重排只是在 top_k 内部换序，没有增益。
    candidate_k = max(top_k * 3, top_k) if rerank_enabled else top_k
    final_k = min(top_k, rerank_limit) if rerank_enabled else top_k

    async def _finish(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """两条路径共用的收尾：按需重排后截断。"""
        if not rerank_enabled:
            if trace is not None:
                trace.update({"mode": "none", "latencyMs": 0, "candidates": len(candidates)})
            return candidates[:top_k]
        from kf_agent.knowledge.rerank import rerank

        return await rerank(query, candidates, limit=final_k, trace=trace)

    vector = await aembed([query])
    if vector:
        client = await _qdrant()
        if client is not None:
            try:
                from qdrant_client.models import FieldCondition, Filter, MatchAny

                conditions = []
                if knowledge_base_ids:
                    conditions.append(
                        FieldCondition(
                            key="knowledge_base_id",
                            match=MatchAny(any=knowledge_base_ids),
                        )
                    )
                hits = await client.search(
                    collection_name=_COLLECTION,
                    query_vector=vector[0],
                    limit=candidate_k,
                    query_filter=Filter(must=conditions) if conditions else None,
                )
                results = [
                    {
                        "id": hit.payload.get("chunk_id"),
                        "text": hit.payload.get("text", ""),
                        "title": hit.payload.get("title", ""),
                        "score": round(float(hit.score), 4),
                        "documentId": hit.payload.get("document_id"),
                        "knowledgeBaseId": hit.payload.get("knowledge_base_id"),
                    }
                    for hit in hits
                    if hit.payload
                ]
                # 过滤掉空文本命中：这类点多半是历史残留，喂给模型只会占 token。
                results = [r for r in results if r["text"]]
                if results:
                    return await _finish(results)
            except Exception as exc:  # noqa: BLE001
                logger.info("vector search failed, falling back to lexical: %s", exc)

    # 词法兜底
    stmt = select(KnowledgeChunk).where(KnowledgeChunk.status == 1)
    if knowledge_base_ids:
        stmt = stmt.where(KnowledgeChunk.knowledge_base_id.in_(knowledge_base_ids))
    tokens = _keywords(query)
    if tokens:
        stmt = stmt.where(
            or_(*[KnowledgeChunk.content.like(f"%{t}%") for t in tokens])
        )
    # 多取一倍行数，给后续打分排序留出淘汰空间。
    stmt = stmt.limit(max(candidate_k * 2, candidate_k))
    rows = (await session.execute(stmt)).scalars().all()
    scored: list[dict[str, Any]] = []
    for row in rows:
        # 用"命中关键词个数"折算一个粗略相关度；封顶 0.95 是为了不给词法结果
        # 虚高的置信度，避免它盖过真正的向量命中。
        hits = sum(1 for t in tokens if t in (row.content or ""))
        score = round(min(0.95, 0.35 + 0.1 * hits), 4)
        if score < min_score:
            continue
        scored.append(
            {
                "id": row.id,
                "text": row.content,
                "title": row.title,
                "score": score,
                "documentId": row.document_id,
                "knowledgeBaseId": row.knowledge_base_id,
            }
        )
    scored.sort(key=lambda r: r["score"], reverse=True)
    return await _finish(scored)


async def _kb_rerank_limit(session, knowledge_base_ids: list[int]) -> int:
    """取被查询知识库中最大的重排上限（0 表示全部关闭重排）。"""
    if not knowledge_base_ids:
        return 0
    rows = (
        await session.execute(
            select(KnowledgeBase.default_rerank_limit).where(
                KnowledgeBase.id.in_(knowledge_base_ids)
            )
        )
    ).scalars().all()
    return max((int(value or 0) for value in rows), default=0)


def _parse_ids(raw: str | None) -> list[int]:
    """从逗号/JSON 风格的字符串里抠出全部整数 id；空值返回空列表。"""
    if not raw:
        return []
    return [int(x) for x in re.findall(r"\d+", raw)]


async def retrieve_for_agent(
    session,
    query: str,
    *,
    knowledge_ids: str | None = None,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """按智能体配置的知识库检索证据。

    每次调用都会写一条 ``t_knowledge_retrieve_log``（命中数、最高分、耗时、重排模式），
    让看板的 RAG 指标是真实数据而非估算。两类旁路写入——FAQ 命中计数与检索日志——
    各自包在 savepoint 里、各自吞异常：统计失败绝不能连累客户拿不到回复。
    """
    from kf_agent.models.knowledge import KnowledgeRetrieveLog

    kb_ids = _parse_ids(knowledge_ids)
    started = time.perf_counter()
    trace: dict[str, Any] = {}
    hits = await search(
        session,
        query,
        knowledge_base_ids=kb_ids or None,
        top_k=top_k,
        trace=trace,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    try:
        from kf_agent.knowledge.faq import increment_faq_hits

        async with session.begin_nested():
            await increment_faq_hits(session, hits)
    except Exception as exc:  # noqa: BLE001 - 命中统计不能阻塞回复
        logger.info("faq hit count failed: %s", exc)
    try:
        async with session.begin_nested():
            session.add(
                KnowledgeRetrieveLog(
                    knowledge_base_id=kb_ids[0] if kb_ids else 0,
                    channel="im",
                    scene=trace.get("mode") or "",
                    question=query,
                    hit_count=len(hits),
                    top_score=float(hits[0].get("score") or 0.0) if hits else 0.0,
                    used_chunk_count=len(hits),
                    latency_ms=elapsed_ms,
                    retrieve_ms=elapsed_ms,
                    created_at=datetime.now(UTC),
                )
            )
            await session.flush()
    except Exception as exc:  # noqa: BLE001 - 指标写入不能阻塞回复
        logger.info("retrieve log write failed: %s", exc)
    return hits
