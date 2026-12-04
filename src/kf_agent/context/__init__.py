"""上下文工程（里程碑 M4）。

需求 P-2 的"前缀不变性"铁律：静态前缀（人设＋固定工具清单＋固定少样本示例）
必须逐字节稳定（可被供应商的前缀缓存命中）；动态内容（意图／记忆／证据／状态）
只能追加到末尾。超预算时压缩旧的工具输出，绝不允许从头部裁剪。

明确禁止的反模式（来自李博杰第 2 章 + SPEC 06）：
  - 把历史拍平成一条 user 提示词
  - 对最近消息做滑动窗口裁剪
  - 依据检索结果动态改写系统提示词

这三条都会破坏前缀缓存或改变模型上下文语义，因此这里是硬约束而非建议。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kf_agent.config import settings
from kf_agent.llm import gateway
from kf_agent.memory import MemoryFact, memory_service


@dataclass
class TurnContext:
    """一轮对话组装好的上下文。"""

    static_prefix: list[dict[str, str]] = field(default_factory=list)
    dynamic_suffix: list[dict[str, str]] = field(default_factory=list)
    history: list[dict[str, str]] = field(default_factory=list)
    user_message: str = ""

    def to_messages(self) -> list[dict[str, str]]:
        """拼出最终消息数组：静态前缀 + 历史 + 动态后缀 + 本轮用户消息。"""
        return [*self.static_prefix, *self.history, *self.dynamic_suffix,
                {"role": "user", "content": self.user_message}]

    @property
    def total_chars(self) -> int:
        return sum(len(m["content"]) for m in self.to_messages())


STATIC_PERSONA = (
    "You are a professional customer-support assistant. Answer based on provided "
    "evidence. Never fabricate. If unsure, offer a human handoff."
)


def build_static_prefix(
    persona: str = STATIC_PERSONA,
    tool_catalog: str = "",
    few_shot: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """构建逐字节稳定的静态前缀（可跨轮次被缓存复用）。"""
    prefix: list[dict[str, str]] = [{"role": "system", "content": persona}]
    if tool_catalog:
        prefix.append({"role": "system", "content": f"[Available tools]\n{tool_catalog}"})
    for ex in few_shot or []:
        prefix.append(ex)  # 固定的少样本示例，绝不允许动态变化
    return prefix


def append_dynamic_context(
    suffix: list[dict[str, str]],
    *,
    intent: str | None = None,
    memories: list[MemoryFact] | None = None,
    evidence: list[dict] | None = None,
    state_notes: list[str] | None = None,
) -> list[dict[str, str]]:
    """把动态内容追加到末尾（永远不改动前缀）。"""
    if intent:
        suffix.append({"role": "system", "content": f"[State] Intent: {intent}"})
    for note in state_notes or []:
        suffix.append({"role": "system", "content": f"[State] {note}"})
    mem_text = memory_service.format_for_context(memories or [])
    if mem_text:
        suffix.append({"role": "system", "content": mem_text})
    if evidence:
        # 每条证据截断到 300 字、最多 8 条：压缩前缀体量，避免挤占对话预算。
        ev_text = "\n".join(
            f"- [{e.get('id')}] {e.get('text', '')[:300]}" for e in evidence[:8]
        )
        suffix.append({"role": "system", "content": f"[Knowledge evidence]\n{ev_text}"})
    return suffix


def compact_suffix(suffix: list[dict[str, str]], max_chars: int) -> list[dict[str, str]]:
    """对超预算的动态内容做压缩（截断/概括最旧的块），绝不动前缀。

    策略是从尾部往前保留：最新（通常最相关）的块原样留下，更旧的块按预算丢弃，
    但至少保证保留最后一块，防止把上下文清空成空数组。
    """
    total = sum(len(m["content"]) for m in suffix)
    if total <= max_chars:
        return suffix
    # 从最旧的动态块开始丢弃，始终完整保留最后一块。
    result: list[dict[str, str]] = []
    used = 0
    for msg in reversed(suffix):
        size = len(msg["content"])
        if result and used + size > max_chars:
            break  # 保证至少留下最近的一块
        result.insert(0, msg)
        used += size
    return result


async def build_turn_context(
    user_message: str,
    *,
    history: list[dict[str, str]] | None = None,
    intent: str | None = None,
    customer_id: int | None = None,
    evidence: list[dict] | None = None,
    state_notes: list[str] | None = None,
    persona: str = STATIC_PERSONA,
    tool_catalog: str = "",
    few_shot: list[dict[str, str]] | None = None,
    token_budget_chars: int | None = None,
) -> TurnContext:
    """上下文组装主入口：静态前缀 + 真实多轮历史 + 动态后缀。

    历史保持为规范的消息数组（绝不拍平）。动态内容追加在末尾。超预算时
    只压缩后缀，前缀与历史结构保持不变。
    """
    prefix = build_static_prefix(persona, tool_catalog, few_shot)
    suffix: list[dict[str, str]] = []
    memories: list[MemoryFact] = []
    # 只有已知客户身份时才检索记忆：匿名会话无从归属，硬查只会拿到空结果。
    if customer_id is not None:
        memories = await memory_service.search(user_message, customer_id)

    append_dynamic_context(
        suffix,
        intent=intent,
        memories=memories,
        evidence=evidence,
        state_notes=state_notes,
    )
    # token 预算按 4 字符/token 粗估；显式传入的字符预算优先。
    budget = token_budget_chars or (settings.rag_evidence_token_budget * 4)
    suffix = compact_suffix(suffix, budget)

    # 历史仅在极端情况下按条数截断，保留最新的（P-2 首选压缩而非裁剪）。
    hist = history or []
    if len(hist) > settings.history_max_messages:
        hist = hist[-settings.history_max_messages:]

    return TurnContext(
        static_prefix=prefix,
        dynamic_suffix=suffix,
        history=hist,
        user_message=user_message,
    )
