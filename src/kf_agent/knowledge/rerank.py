"""RAG 重排（需求 P2-1）。

检索返回的候选按向量距离排序，召回尚可但精度不足：排在首位的往往是"语义相邻
的另一段"，而不是真正回答问题的那一段。重排的作用就是在候选进入提示词之前
重新排一遍序。

两个后端：

* ``dashscope`` —— GTE 重排接口（``gte-rerank-v2``），配置了 API key 时启用。
  调用受 ``rerank_timeout_ms`` 约束（默认 200 毫秒）：上游变慢或宕机时直接
  保留原始顺序，保证重排故障绝不会拖住回复。
* ``lexical`` —— 基于查询词与标题命中的本地确定性打分器。不依赖网络与密钥，
  永远可用，用作兜底以及本地开发环境。

重排只改变顺序，不改变相关性语义：每个候选保留原有的向量/词法 ``score``，
另外补一个 ``rerankScore``，调用方仍可基于原始分数做阈值过滤。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import httpx

from kf_agent.config import settings

logger = logging.getLogger(__name__)

_DASHSCOPE_RERANK_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
)
_CJK = re.compile(r"[一-鿿]")


def _terms(query: str) -> list[str]:
    """提取查询词与中文二元字组，规则与词法检索器保持一致。"""
    tokens = [t for t in re.split(r"[\s,，。！？、;；:：()（）]+", query or "") if len(t) >= 2]
    bigrams: list[str] = []
    for token in tokens:
        if _CJK.search(token):
            bigrams.extend(token[i : i + 2] for i in range(len(token) - 1))
    if not tokens and query.strip():
        tokens = [query.strip()]
    return list(dict.fromkeys(tokens + bigrams))[:16]


def lexical_scores(query: str, candidates: list[dict[str, Any]]) -> list[float]:
    """按"查询词覆盖率 + 标题命中"打分，结果落在 ``[0, 1]``。

    标题命中额外加 0.15：标题通常概括了段落主题，命中标题的候选比正文偶然
    出现同词更可能相关。总分封顶 1.0，避免多次加分越界。
    """
    terms = _terms(query)
    if not terms:
        return [0.0 for _ in candidates]
    scores: list[float] = []
    for item in candidates:
        text = str(item.get("text") or "")
        title = str(item.get("title") or "")
        text_hits = sum(1 for t in terms if t in text)
        title_hits = sum(1 for t in terms if t in title)
        coverage = text_hits / len(terms)
        scores.append(round(min(1.0, coverage + 0.15 * title_hits), 4))
    return scores


def _apply_scores(
    candidates: list[dict[str, Any]],
    scores: list[float],
    base_weight: float = 0.6,
    limit: int = 0,
) -> list[dict[str, Any]]:
    """把重排分与检索分加权融合后排序并截断。

    融合而非直接覆盖，是因为重排模型只看"问答匹配度"、丢失了向量语义距离的信息；
    保留 60% 的原始分可防止重排把本来正确的语义命中挤出去。
    这里对候选做浅拷贝，避免副作用污染调用方持有的原始列表。
    """
    ranked: list[dict[str, Any]] = []
    for item, score in zip(candidates, scores, strict=False):
        copy = dict(item)
        copy["rerankScore"] = round(float(score), 4)
        base = float(item.get("score") or 0.0)
        copy["_blend"] = base_weight * base + (1 - base_weight) * float(score)
        ranked.append(copy)
    ranked.sort(key=lambda r: (r["_blend"], r["rerankScore"]), reverse=True)
    # 融合分只是中间量，不能泄漏给下游（前端与日志契约里没有这个字段）。
    for item in ranked:
        item.pop("_blend", None)
    return ranked[:limit] if limit > 0 else ranked


async def _dashscope_rerank(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    limit: int,
) -> list[float] | None:
    """调用 DashScope 重排接口，按候选原始下标回填分数。

    返回 None 表示"本后端没能给出有效结果"（缺密钥、响应为空），由调用方转本地打分。
    接口未返回的候选保持 0 分，因此上游被截断的结果不会凭空获得高分。
    """
    api_key = settings.rerank_api_key or settings.dashscope_api_key
    if not api_key:
        return None
    payload = {
        "model": settings.rerank_model,
        "input": {
            "query": query,
            # 单篇截断到 2000 字：重排接口按 token 计费且有长度上限，
            # 长尾内容对判定帮助有限，不值得为它付全量成本。
            "documents": [str(c.get("text") or "")[:2000] for c in candidates],
        },
        "parameters": {"top_n": len(candidates), "return_documents": False},
    }
    timeout = max(settings.rerank_timeout_ms, 50) / 1000
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        response = await client.post(
            _DASHSCOPE_RERANK_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
        )
        response.raise_for_status()
        data = response.json()
    results = (data.get("output") or {}).get("results") or []
    if not results:
        return None
    scores = [0.0] * len(candidates)
    for item in results:
        index = int(item.get("index", -1))
        if 0 <= index < len(scores):
            scores[index] = float(item.get("relevance_score") or 0.0)
    return scores


async def rerank(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    limit: int = 0,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """重排 ``candidates``，``limit`` 为正数时只返回前 ``limit`` 条。

    ``trace`` 会被填入 ``mode``/``latencyMs``/``candidates``，供检索日志与调试台使用。
    整个流程不抛异常：重排是"锦上添花"，任何失败都退化为本地打分而非中断检索。
    """
    started = time.perf_counter()
    if not candidates:
        if trace is not None:
            trace.update({"mode": "none", "latencyMs": 0, "candidates": 0})
        return []
    if limit <= 0:
        limit = len(candidates)

    mode = "lexical"
    scores: list[float] | None = None
    if settings.rerank_provider == "dashscope" and (settings.rerank_api_key or settings.dashscope_api_key):
        try:
            # 双层超时（wait_for 与 httpx timeout）是有意冗余的：
            # wait_for 兜住 DNS/连接等 httpx 超时管不到的挂起场景。
            scores = await asyncio.wait_for(
                _dashscope_rerank(query, candidates, limit=limit),
                timeout=max(settings.rerank_timeout_ms, 50) / 1000,
            )
            if scores is not None:
                mode = "dashscope"
        except Exception as exc:  # noqa: BLE001 - 重排绝不能打断检索
            logger.info("rerank provider unavailable, keeping lexical order: %s", exc)
            scores = None
    if scores is None:
        scores = lexical_scores(query, candidates)

    ranked = _apply_scores(candidates, scores, limit=limit)
    if trace is not None:
        trace.update(
            {
                "mode": mode,
                "latencyMs": int((time.perf_counter() - started) * 1000),
                "candidates": len(candidates),
            }
        )
    return ranked


__all__ = ["lexical_scores", "rerank"]
