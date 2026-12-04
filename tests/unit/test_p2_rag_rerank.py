"""P2-1: RAG rerank — order changes, latency budget, graceful degradation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from kf_agent.config import settings
from kf_agent.knowledge import service as knowledge_service
from kf_agent.knowledge.rerank import rerank
from kf_agent.models.knowledge import KnowledgeBase, KnowledgeChunk, KnowledgeRetrieveLog


def _chunk(kb_id: int, text: str, title: str = "") -> KnowledgeChunk:
    now = datetime.now(UTC)
    return KnowledgeChunk(
        knowledge_base_id=kb_id,
        title=title,
        content=text,
        status=1,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
async def test_lexical_rerank_reorders_by_query_terms():
    candidates = [
        {"id": 1, "text": "与问题无关的段落", "title": "", "score": 0.9},
        {"id": 2, "text": "退款流程：提交订单号后 24 小时到账", "title": "", "score": 0.8},
    ]
    trace: dict = {}
    ranked = await rerank("退款怎么处理", candidates, limit=2, trace=trace)
    assert ranked[0]["id"] == 2
    assert ranked[0]["rerankScore"] > ranked[1]["rerankScore"]
    assert trace["mode"] == "lexical"
    assert trace["candidates"] == 2
    assert trace["latencyMs"] < 200  # local scorer stays inside the budget


@pytest.mark.asyncio
async def test_rerank_limit_cuts_the_pool():
    candidates = [
        {"id": i, "text": "退款" if i == 3 else "其他", "title": "", "score": 0.5}
        for i in range(5)
    ]
    ranked = await rerank("退款", candidates, limit=2)
    assert len(ranked) == 2
    assert ranked[0]["id"] == 3


@pytest.mark.asyncio
async def test_provider_failure_keeps_working(monkeypatch):
    async def broken(*_args, **_kwargs):
        raise TimeoutError("provider slow")

    monkeypatch.setattr(settings, "rerank_provider", "dashscope")
    monkeypatch.setattr(settings, "rerank_api_key", "test-key")
    monkeypatch.setattr("kf_agent.knowledge.rerank._dashscope_rerank", broken)
    trace: dict = {}
    ranked = await rerank(
        "退款",
        [{"id": 1, "text": "退款说明", "score": 0.5}],
        trace=trace,
    )
    assert [item["id"] for item in ranked] == [1]
    assert trace["mode"] == "lexical"


@pytest.mark.asyncio
async def test_search_uses_kb_rerank_limit_and_logs_a_trace(db_session, monkeypatch):
    async def no_embedding(_texts):
        return None

    monkeypatch.setattr(knowledge_service, "aembed", no_embedding)
    kb = KnowledgeBase(name="退款库", default_rerank_limit=2, status=0)
    db_session.add(kb)
    await db_session.flush()
    for i, text in enumerate(
        ["退款需要订单号", "退款一般 24 小时到账", "退款可以原路退回", "无关内容", "退款客服"]
    ):
        db_session.add(_chunk(kb.id, text))
    await db_session.flush()

    trace: dict = {}
    hits = await knowledge_service.search(
        db_session,
        "退款",
        knowledge_base_ids=[kb.id],
        top_k=5,
        trace=trace,
    )
    assert len(hits) == 2  # default_rerank_limit caps the final evidence
    assert trace["mode"] == "lexical"
    assert all("退款" in hit["text"] for hit in hits)


@pytest.mark.asyncio
async def test_rerank_off_keeps_retrieval_order(db_session, monkeypatch):
    async def no_embedding(_texts):
        return None

    monkeypatch.setattr(knowledge_service, "aembed", no_embedding)
    kb = KnowledgeBase(name="普通库", default_rerank_limit=0, status=0)
    db_session.add(kb)
    await db_session.flush()
    db_session.add(_chunk(kb.id, "退款说明"))
    db_session.add(_chunk(kb.id, "退款说明补充"))
    await db_session.flush()

    trace: dict = {}
    hits = await knowledge_service.search(
        db_session, "退款", knowledge_base_ids=[kb.id], top_k=5, trace=trace
    )
    assert len(hits) == 2
    assert trace["mode"] == "none"
    assert all("rerankScore" not in hit for hit in hits)


@pytest.mark.asyncio
async def test_retrieve_for_agent_writes_a_retrieve_log(db_session, monkeypatch):
    async def no_embedding(_texts):
        return None

    monkeypatch.setattr(knowledge_service, "aembed", no_embedding)
    kb = KnowledgeBase(name="日志库", status=0)
    db_session.add(kb)
    await db_session.flush()
    db_session.add(_chunk(kb.id, "礼包未到账请提供订单号"))
    await db_session.flush()

    hits = await knowledge_service.retrieve_for_agent(
        db_session, "礼包未到账", knowledge_ids=str(kb.id)
    )
    assert hits
    log = (await db_session.execute(select(KnowledgeRetrieveLog))).scalars().one()
    assert log.knowledge_base_id == kb.id
    assert log.question == "礼包未到账"
    assert log.hit_count == len(hits)
    assert log.top_score >= 0
    assert log.latency_ms >= 0
