"""输出校验：引用幻觉闸门（对应里程碑 M3，需求 P-4）。

核心规则只有一条：**回复里出现的任何知识编号，必须真实存在于本轮的检索证据中**。
违反即一票否决，改走兜底话术。

为什么这条规则值得单独设闸：客服场景里，"客户会相信"是最危险的前提。
模型编一个不存在的 [KB-999] 出来，客户不会去查证，只会把错误答案当真。
宁可回复"我不确定，帮您转人工"，也不能让一句无据可依的话发出去。

附带一条弱校验：本轮完全没有证据可用时，也不允许模型"基于常识"硬答，
必须走兜底——因为无法保证模型说的不是凭空编造。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 识别三种引用标记写法：[KB-123]、[知识:123]、[ref:abc]
# 三种都支持是因为模型在不同提示词下会自发选择不同写法，全部识别才能兜住。
_CITATION_PATTERNS = [
    re.compile(r"\[KB-(\w+)\]", re.IGNORECASE),
    re.compile(r"\[知识[:：](\w+)\]", re.IGNORECASE),
    re.compile(r"\[ref[:：](\w+)\]", re.IGNORECASE),
]


@dataclass
class ValidationResult:
    valid: bool                                    # 是否通过校验
    reason: str = ""                               # 未通过的原因代码
    invalid_citations: list[str] | None = None     # 查无实据的引用编号
    requires_fallback: bool = False                # 是否强制走兜底话术


def extract_citations(reply: str) -> list[str]:
    """从回复正文里抽出所有被引用的知识编号。"""
    ids: list[str] = []
    for pattern in _CITATION_PATTERNS:
        ids.extend(pattern.findall(reply))
    return ids


def validate_output(
    reply: str,
    evidence_ids: list[str],
    *,
    knowledge_required: bool = True,
) -> ValidationResult:
    """对照本轮检索证据校验回复。

    参数:
        reply: 模型生成的回复正文。
        evidence_ids: 本轮真正检索到的知识片段编号。
        knowledge_required: 为 True 时，没有证据即视为不可作答，强制走兜底。

    规则（需求 P-4 幻觉一票否决）:
        1. 回复中的每个引用编号都必须能在 evidence_ids 里找到。
        2. 若要求基于知识库作答而证据为空，则判定不可作答复，要求兜底。
    """
    evidence_set = {str(e) for e in evidence_ids}
    citations = extract_citations(reply)
    # 差集即"编造出来的引用"，只要非空就整条回复作废，不做部分采信。
    invalid = [c for c in citations if c not in evidence_set]
    if invalid:
        return ValidationResult(
            valid=False,
            reason="citation_hallucination",
            invalid_citations=invalid,
        )
    if knowledge_required and not evidence_set:
        return ValidationResult(
            valid=False,
            reason="no_evidence_requires_fallback",
            requires_fallback=True,
        )
    return ValidationResult(valid=True)
