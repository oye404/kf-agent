"""两级意图识别（里程碑 M4）。

第一级（L1）：规则快通道——强信号白名单，确定性判断、零模型成本。
第二级（L2）：模型兜底分类器，采用 Pydantic 结构化输出，并配有超时熔断。

依据用户决策与 PRD 04：规则只是"快通道"而非"闸门"，模型负责覆盖规则
覆盖不到的长尾（旧实现把所有长尾都归成 business_question@0.7，等于没分）。
这意味着规则命中优先、未命中必定落到模型，二者是接力而非互斥关系。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from kf_agent.config import settings
from kf_agent.llm import LLMGateway

IntentLabel = Literal[
    "greeting", "thanks", "end_conversation", "handoff_request", "complaint",
    "ticket_request", "confirmation", "ambiguous_question", "business_question",
    "emotion_escalation",
]


class IntentResult(BaseModel):
    intent: IntentLabel
    confidence: float = Field(ge=0.0, le=1.0)
    extracted_entities: dict[str, str | int | float] = Field(default_factory=dict)
    reasoning: str = ""
    source: Literal["rule", "llm", "fallback"] = "fallback"


# === L1：强信号白名单（顺序即优先级，靠前的规则先匹配） ===
# 矩阵里每条是（关键词元组, 意图标签, 置信度, 说明）。顺序有讲究：
# 转人工/投诉这类高风险意图排在问候之前，避免"你好，我要投诉"被判成问候。
_RULES: list[tuple[tuple[str, ...], IntentLabel, float, str]] = [
    (("转人工", "人工客服", "真人客服", "人工服务"), "handoff_request", 0.95, "explicit handoff request"),
    (("投诉", "举报", "曝光", "12315", "起诉", "律师"), "complaint", 0.92, "complaint signal"),
    (("工单", "报障", "登记问题", "售后登记"), "ticket_request", 0.90, "ticket request"),
    (("你好", "您好", "在吗", "hello", "hi"), "greeting", 0.98, "greeting"),
    (("谢谢", "感谢", "辛苦了", "thank"), "thanks", 0.95, "thanks"),
    (("再见", "拜拜", "没事了", "结束"), "end_conversation", 0.90, "conversation end"),
    (("确认", "好的", "是的"), "confirmation", 0.80, "confirmation"),
]


def normalize(text: str) -> str:
    """规则匹配前的归一化：去首尾空白并转小写。"""
    return text.strip().lower()


def match_rule(text: str) -> IntentResult | None:
    """L1：命中强信号关键词。无规则命中时返回 None。"""
    t = normalize(text)
    for keywords, label, confidence, reason in _RULES:
        if any(kw in t for kw in keywords):
            return IntentResult(intent=label, confidence=confidence, reasoning=reason, source="rule")
    return None


_LLM_SYSTEM = """You are an intent classifier for a customer-support system.
Classify the user message into exactly one intent label. Extract key entities
(order numbers, amounts, product names). Be conservative with confidence.
Intents: greeting, thanks, end_conversation, handoff_request, complaint,
ticket_request, confirmation, ambiguous_question, business_question, emotion_escalation.
"""


@dataclass
class IntentClassifier:
    gateway: LLMGateway = field(default_factory=LLMGateway)
    few_shot: list[dict[str, str]] = field(default_factory=list)

    async def classify(self, text: str) -> IntentResult:
        """两级分类：先走规则快通道，再交给模型，最后安全兜底。"""
        # L1：规则快通道，命中即返回，省下一次模型调用。
        rule_result = match_rule(text)
        if rule_result:
            return rule_result

        # L2：模型兜底，带超时熔断。
        if not self.gateway.is_configured():
            return self._fallback(text)

        try:
            return await asyncio.wait_for(
                self._llm_classify(text),
                timeout=settings.intent_llm_timeout_ms / 1000.0,
            )
        except (TimeoutError, Exception):
            # 超时或解析失败都退回规则兜底——意图识别绝不能阻塞回复主流程。
            return self._fallback(text)

    async def _llm_classify(self, text: str) -> IntentResult:
        messages: list[dict[str, str]] = [{"role": "system", "content": _LLM_SYSTEM}]
        # 少样本示例（M6 会从 intent_examples 集合里填充）。
        for ex in self.few_shot[: settings.intent_few_shot_k]:
            messages.append({"role": "user", "content": ex.get("text", "")})
            messages.append(
                {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "intent": ex.get("intent", "business_question"),
                            "confidence": 0.9,
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        messages.append({"role": "user", "content": text})
        # 温度固定为 0：分类任务需要可复现的确定性输出。
        result = await self.gateway.astructured(messages, IntentResult, temperature=0.0)
        result.source = "llm"
        return result

    def _fallback(self, text: str) -> IntentResult:
        """规则兜底的最后一招：过短或含糊 -> ambiguous；其余落到 business_question。"""
        t = normalize(text)
        if len(t) <= 3 or any(kw in t for kw in ("怎么办", "帮我看看", "怎么回事")):
            return IntentResult(
                intent="ambiguous_question", confidence=0.82,
                reasoning="fallback short/vague", source="fallback",
            )
        return IntentResult(
            intent="business_question", confidence=0.70,
            reasoning="fallback default", source="fallback",
        )
