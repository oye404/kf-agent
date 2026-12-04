"""ReAct 循环的状态载体（对应里程碑 M3）。

这是一个 ``TypedDict``，即"带类型标注的字典"：所有图节点共享同一个字典对象，
节点只增改自己关心的键，不需要逐层传参。声明为 ``total=False`` 表示
每个键都是可选的——这样中间态（比如还没调用过工具）不必先把所有字段填满。

可以把它理解为一次"对话轮次"的全部事实：输入了什么、查到什么、花了多少钱、
走到哪一步、最后以什么方式收尾。
"""

from __future__ import annotations

from typing import Any, TypedDict

from kf_agent.agent.circuit_breaker import CircuitBreaker


class AgentState(TypedDict, total=False):
    # === 输入：这一轮从哪来 ===
    conversation_id: int          # 会话 id，工具与审计都用它做归属
    message_id: int               # 触发本轮的用户消息 id，回填到 SSE 的结束事件
    user_message: str             # 客户原话，后续所有推理都基于它
    customer_id: int | None       # 已识别的客户身份；为 None 表示游客

    # === 上下文装配（由意图识别 M4 与上下文引擎填充）===
    intent: str                            # 意图标签，如 order_status / complaint
    intent_confidence: float               # 意图置信度，低置信度时路由策略会保守处理
    memories: list[dict[str, Any]]         # 长期记忆召回的事实（Mem0）
    evidence: list[dict[str, Any]]         # 检索到的知识片段，元素形如 {id, text, score}
    system_prompt: str                     # 实际生效的系统提示词，留档备查
    messages: list[dict[str, str]]         # 真正发给模型的消息数组
    #: 本轮使用的 Langfuse 提示词对象，用于把生成结果关联到具体版本（可缺省）。
    langfuse_prompt: Any
    #: 托管提示词的可读版本号，形如 ``name@version``，未使用托管时为内置版本。
    system_prompt_version: str

    # === ReAct 循环的过程记录 ===
    steps: int                                   # 已消耗的模型步数，与 max_steps 比较防死循环
    max_steps: int                               # 本轮步数上限
    llm_breaker: CircuitBreaker                  # 模型调用熔断器
    tool_breaker: CircuitBreaker                 # 工具调用熔断器
    tool_calls: list[dict[str, Any]]             # 已执行的工具调用全量记录，用于回放与前端展示
    pending_tool_calls: list[dict[str, Any]]     # 模型刚提出、尚未执行的调用
    tool_results: list[dict[str, Any]]           # 工具返回结果的摘要
    tool_errors: list[str]                       # 工具失败原因，会作为上下文回喂模型
    accumulated_cost_usd: float                  # 本轮累计花费（美元），用于成本上限判断
    prompt_tokens: int                           # 输入 token 累计
    completion_tokens: int                       # 输出 token 累计
    audit_run_id: int | None                     # 审计运行 id，同时充当工具幂等键的一部分

    # === 输出与终态 ===
    reply_text: str                # 最终要发给客户的文本
    validation_reason: str         # 校验未通过的原因，决定兜底话术的语气
    terminal_action: str           # 终态：reply / handoff / clarify / fallback / hitl_pending / error
    handoff_reason: str            # 转人工原因，写进工单与看板
    hitl_checkpoint_id: str | None # 待确认操作的检查点 id，员工确认时按它找回现场
    hitl_pending_tool: str | None  # 待确认的工具名
    hitl_pending_args: Any         # 待确认的工具参数
    citations: list[str]           # 回复中实际引用的知识编号
