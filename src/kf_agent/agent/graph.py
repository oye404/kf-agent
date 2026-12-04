"""ReAct 智能体主循环（对应里程碑 M3）。

拓扑结构：

    prepare_turn -> call_llm -> route
        route -> execute_tools -> call_llm   反复循环，受最大步数与熔断器双重限制
        route -> validate_output -> 正常回复 / 兜底回复（引用幻觉一票否决）
        route -> handoff                     成本超限 / 熔断打开 / 用户明确要求转人工

两条贯穿全局的设计约束：

1. 模型永远不直接产生副作用。所有工具调用都必须经过 ``PolicyGuard``（里程碑 M10）
   的策略裁决与 ``ToolDispatcher`` 的统一分发，模型只是"提议"，平台才是"执行者"。
2. 写类工具（如建工单）必须经过人工确认（需求 P-14）。平台会把这类调用挂起成
   检查点，等员工在工作台点确认后才真正落库，模型侧感知不到这个间隙。

实现说明（v2 · LangGraph 编排）：
主循环已由手写 ``while True`` 平移为 LangGraph ``StateGraph`` 的条件边编排。
业务节点（prepare_turn / call_llm / route / execute_tools / validate_output /
fallback）保持不变、仍是可单测的独立方法；图只负责控制流。刻意**不配置
checkpointer**：AgentState 内含 CircuitBreaker / DB Session 等不可序列化对象，
且一轮对话的生命周期由外层 API 管理，无需框架持久化。这样节点可以继续原地
mutate 同一个 state 字典，与旧的调用契约 ``run(state) -> (state, events)`` 完全一致。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from kf_agent.agent.circuit_breaker import CircuitBreaker, CircuitOpenError
from kf_agent.agent.state import AgentState
from kf_agent.agent.validation import ValidationResult, validate_output
from kf_agent.config import settings
from kf_agent.infra.observability import (
    end_span,
    observe,
    span_scope,
    update_current_trace,
)
from kf_agent.llm import LLMGateway, LLMUsage
from kf_agent.llm.events import SSEEvent, sse_format

# 一轮对话的终态动作。调用方（消息 API / SSE 通道）据此决定如何收尾：
# 是否发消息、是否建工单请求、是否把会话转入人工队列。
TERMINAL_REPLY = "reply"                # 正常回复客户
TERMINAL_HANDOFF = "handoff"            # 移交人工坐席
TERMINAL_FALLBACK = "fallback"          # 降级兜底话术（不编造答案）
TERMINAL_HITL = "hitl_pending"          # 挂起等待人工确认写操作
TERMINAL_ERROR = "error"                # 流程异常终止
#: 轮次执行期间员工抢占了会话，本轮的机械产出必须作废。
TERMINAL_INTERRUPTED = "interrupted"


class _RunState(TypedDict):
    """LangGraph 图 state 的单一容器。

    直接把 AgentState 的字段摊开做 channel 会丢掉"初始 state 里没有的键"
    （如 terminal_action / reply_text），且 CircuitBreaker / Session 等非序列化
    对象也会被 channel 层处理。用一个 data 字段持有整个 AgentState 对象，
    节点原地 mutate 后原样返回，行为与旧的手写循环完全等价。
    """

    data: AgentState


# 内置系统提示词。
# 注意：这是运行时喂给模型的指令，属于"行为的一部分"而非注释，必须保持英文原文，
# 翻译会直接改变模型的判定逻辑与输出格式（例如 HANDOFF: 前缀的精确匹配）。
# 如需调整措辞，请通过 Langfuse 托管提示词覆盖（见 ``managed_prompt``），不要改这里。
SYSTEM_PROMPT = """You are a professional customer-support assistant for an AI helpdesk.
Answer concisely and accurately based ONLY on provided evidence.
- Cite knowledge chunks using [KB-<id>] markers.
- If evidence is insufficient, say so and offer to hand off to a human.
- Never fabricate facts, order numbers, or delivery times.
- For ANY question about a specific order, payment, delivery or ticket, you MUST
  call the matching tool (query_order / query_user_profile / create_ticket) before
  answering. Never guess an order status. If the customer is already identified,
  call query_order with no arguments to list their orders.
- Writing actions (create_ticket) require the customer's confirmation and are
  suspended automatically; do NOT ask for confirmation yourself and do NOT wait
  for the customer to repeat the request — call the tool now when they asked for
  it, the platform inserts the confirmation step.
- To transfer to a human, respond with exactly: HANDOFF: <reason>
"""


class AgentGraph:
    """ReAct 智能体主循环。

    所有外部依赖（模型网关、意图分类器、数据库会话、工具策略、审计写入器）
    都从构造函数注入，默认为生产实现。这样单元测试可以塞入假网关与内存会话，
    无需起数据库或调用真实模型。
    """

    def __init__(
        self,
        gateway: LLMGateway | None = None,
        classifier=None,
        use_context_engine: bool = True,
        session: Any = None,
        tool_policy: Any = None,
        audit: Any = None,
        tool_names: list[str] | None = None,
        skill_instruction: str = "",
    ) -> None:
        self.gateway = gateway or LLMGateway()
        from kf_agent.intent import IntentClassifier
        self.classifier = classifier or IntentClassifier(gateway=self.gateway)
        self.use_context_engine = use_context_engine
        self.session = session
        self.audit = audit
        self.tool_names = tool_names
        # 技能指令会被拼进每一轮的系统提示词末尾。
        # 这是 ``AIAgent.skill_ids`` 在运行时的落地方式：数据库里只存技能 id，
        # 具体话术在构造图的时候才展开成文本。
        self.skill_instruction = (skill_instruction or "").strip()
        from kf_agent.tools import PolicyGuard, ToolPolicy

        # 策略可能以 JSON 字符串（数据库原始值）、字典或已解析对象传入，
        # ToolPolicy.parse 负责把三种形态统一成一份策略对象。
        self.policy = (
            tool_policy
            if isinstance(tool_policy, ToolPolicy)
            else ToolPolicy.parse(tool_policy)
        )
        self.guard = PolicyGuard(policy=self.policy)

    def initial_state(
        self,
        user_message: str,
        conversation_id: int = 0,
        message_id: int = 0,
        customer_id: int | None = None,
        evidence: list[dict[str, Any]] | None = None,
    ) -> AgentState:
        """构造一轮对话的初始状态。

        每轮都会新建两个熔断器，作用域是"本轮"而不是"本会话"：
        同一会话的上一轮失败不应连坐下一轮，否则用户会被一次抖动长期拒之门外。
        """
        return AgentState(
            conversation_id=conversation_id,
            message_id=message_id,
            user_message=user_message,
            customer_id=customer_id,
            evidence=evidence or [],
            steps=0,
            max_steps=settings.agent_max_steps,
            llm_breaker=CircuitBreaker(
                failure_threshold=settings.circuit_breaker_failure_threshold,
                reset_timeout_s=settings.circuit_breaker_reset_timeout_s,
            ),
            tool_breaker=CircuitBreaker(
                failure_threshold=settings.circuit_breaker_failure_threshold,
                reset_timeout_s=settings.circuit_breaker_reset_timeout_s,
            ),
            tool_calls=[],
            pending_tool_calls=[],
            tool_results=[],
            accumulated_cost_usd=0.0,
            citations=[],
        )

    @observe(name="agent.prepare_turn")
    async def prepare_turn(self, state: AgentState) -> AgentState:
        """组装本轮要发给模型的完整上下文，并完成意图识别。

        上下文分两段：静态前缀（人设 + 工具清单 + 技能指令，可被提示词平台托管覆盖）
        与动态后缀（意图、记忆、检索证据），拼装逻辑在 ``build_turn_context``。
        """
        # 意图分类放在最前面：后续的上下文拼装、状态提示、路由规则都依赖它。
        # 已带意图则跳过，避免重复计费（重试路径会复用已有状态）。
        if not state.get("intent"):
            intent_result = await self.classifier.classify(state["user_message"])
            state["intent"] = intent_result.intent
            state["intent_confidence"] = intent_result.confidence

        evidence = state.get("evidence", [])

        # 可选地从 Langfuse 拉取托管系统提示词（带版本号与标签解析）。
        # 拉取失败时返回 None，此时回退到内置文本——这是刻意设计的降级路径：
        # 提示词服务故障不应该让整个客服系统不可用。
        managed_prompt = self.managed_prompt()
        if managed_prompt is not None:
            state["langfuse_prompt"] = managed_prompt.raw
            state["system_prompt_version"] = f"{managed_prompt.name}@{managed_prompt.version}"
        base_system = managed_prompt.text if managed_prompt is not None else SYSTEM_PROMPT

        # 把"模型实际拿到了什么"写进链路追踪。
        # 没有这一步，事后就无法区分两种失败：是检索没召回，还是召回了但模型没用。
        update_current_trace(
            metadata={
                "intent": state.get("intent"),
                "intentConfidence": round(float(state.get("intent_confidence") or 0.0), 3),
                "evidenceCount": len(evidence),
                "evidenceIds": [str(e.get("id")) for e in evidence][:20],
                "systemPromptVersion": state.get("system_prompt_version") or "builtin",
            }
        )

        if self.use_context_engine:
            from kf_agent.context import build_turn_context

            context_kwargs: dict[str, Any] = {}
            if managed_prompt is not None:
                # 托管提示词只替换静态前缀里的人设段，动态后缀（意图/记忆/证据）
                # 仍由上下文引擎生成，保证两套来源不会互相打架。
                context_kwargs["persona"] = base_system
            ctx = await build_turn_context(
                state["user_message"],
                intent=state.get("intent"),
                customer_id=state.get("customer_id"),
                evidence=evidence,
                state_notes=self._state_notes(state),
                tool_catalog=self.tool_catalog(),
                **context_kwargs,
            )
            state["messages"] = ctx.to_messages()
            state["system_prompt"] = (
                ctx.static_prefix[0]["content"] if ctx.static_prefix else base_system
            )
            # 技能指令挂在系统消息尾部而不是单独开一条 system 消息：
            # 多数厂商对"只允许一条 system 消息"有硬性要求，追加最安全。
            if self.skill_instruction:
                messages = list(state["messages"])
                if messages and messages[0].get("role") == "system":
                    messages[0] = {
                        **messages[0],
                        "content": messages[0]["content"] + "\n\n[Skills]\n" + self.skill_instruction,
                    }
                else:
                    messages.insert(
                        0, {"role": "system", "content": "[Skills]\n" + self.skill_instruction}
                    )
                state["messages"] = messages
            return state

        # 降级路径：不走上下文引擎，只拼一个最小可用的消息列表。
        # 部分单元测试和 M2 时期的兼容调用会走到这里。
        system = base_system
        if self.skill_instruction:
            system += "\n\n[Skills]\n" + self.skill_instruction
        if not evidence:
            # 明确告诉模型"没有证据"，把"不知道就说不知道"变成显式指令而非默认期待。
            system += "\n\nIMPORTANT: No knowledge evidence was retrieved. Do not invent facts; offer a human handoff."
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        if state.get("intent"):
            messages.append(
                {"role": "system", "content": f"[State] Detected intent: {state['intent']} "
                 f"(confidence {state.get('intent_confidence', 0):.2f})."}
            )
        if evidence:
            # 每条证据截断到 300 字、最多 8 条，控制前缀长度避免挤占对话预算。
            evidence_text = "\n".join(
                f"- [{e.get('id')}] {e.get('text', '')[:300]}" for e in evidence[:8]
            )
            messages.append({"role": "system", "content": f"[Knowledge evidence]\n{evidence_text}"})
        messages.append({"role": "user", "content": state["user_message"]})
        state["messages"] = messages
        state["system_prompt"] = system
        return state

    def tool_catalog(self) -> str:
        """生成写进提示词前缀的工具清单文本。

        清单来源于工具注册表，而非手写常量——保证"模型看到的工具"与
        "平台真正注册的工具"永远是同一份真相。
        """
        from kf_agent.tools import tool_catalog_text

        return tool_catalog_text(self.effective_tool_names())

    def managed_prompt(self):
        """取 Langfuse 托管的系统提示词；未配置或拉取失败时返回 None 走内置文本。"""
        from kf_agent.infra.prompts import configure_from_settings

        return configure_from_settings()

    def effective_tool_names(self) -> list[str]:
        """计算本智能体真正可见的工具集。

        两道过滤叠加：先按组织级策略（允许/禁止清单）筛，再按智能体自身的
        ``tool_names`` 白名单收窄。取交集而非并集，避免"组织放行"被误解成"智能体可用"。
        """
        from kf_agent.tools import list_tools

        names = [s.name for s in list_tools() if self.policy.allows(s.name)]
        if self.tool_names is not None:
            allowed = set(self.tool_names)
            names = [n for n in names if n in allowed]
        return names

    async def _audit_step(
        self,
        state: AgentState,
        step_type: str,
        status: str = "succeeded",
        output: Any = None,
        error: str | None = None,
        duration_ms: int = 0,
    ) -> None:
        """写入一条执行步骤审计记录。

        审计是旁路能力：这里吞掉所有异常。审计库挂了最多丢痕迹，
        绝不能因此让客户的咨询得不到回复。
        """
        if self.audit is None:
            return
        try:
            await self.audit.record_step(
                agent_run_id=state.get("audit_run_id"),
                step_index=state.get("steps", 0),
                step_type=step_type,
                status=status,
                output_preview=output,
                error_message=error,
                duration_ms=duration_ms,
            )
        except Exception:  # pragma: no cover - 审计失败绝不能影响回复主流程
            pass

    def _state_notes(self, state: AgentState) -> list[str]:
        """把隐式状态翻译成模型能读懂的显式提示。

        模型无法感知数据库里的会话状态（谁在说话、有没有身份、该不该查单），
        只能读文本。这里把这些前提转成自然语言提示注入上下文，
        否则模型会在"客户已登录"的情况下仍追问订单号。
        """
        notes: list[str] = []
        # 情绪升级场景：先安抚再解决，并提示可以考虑转人工。
        if state.get("intent") in ("complaint", "emotion_escalation"):
            notes.append("Customer may be upset — be empathetic and consider handoff.")
        # 已识别客户身份：工具会自动带上身份执行，禁止再向客户索要订单号。
        if state.get("customer_id"):
            notes.append(
                f"Customer identity is known (customer_id={state['customer_id']}). "
                "Tool calls are executed with this identity automatically; do not ask "
                "the customer for an order number if query_order can resolve it."
            )
        # 涉单类意图：强制先查工具再作答，杜绝凭印象编造订单状态。
        order_like = {"order_status", "refund", "business_question", "complaint", "ticket"}
        if state.get("intent") in order_like or state.get("intent") == "ticket_request":
            notes.append(
                "Order/payment facts must come from tools. Call query_order first "
                "(no arguments lists the authenticated customer's orders), then answer. "
                "If the customer asked to open a ticket, call create_ticket immediately."
            )
        return notes

    @observe(name="agent.llm")
    async def call_llm(self, state: AgentState) -> AgentState:
        """调用模型，并做成本核算与故障隔离。

        三条提前退出路径，优先级依次是：熔断打开 -> 成本超限 -> 网关未配置。
        任何一条命中都直接改终态返回，不再浪费一次模型调用。
        """
        breaker = state["llm_breaker"]
        try:
            breaker.check()
        except CircuitOpenError:
            # 模型服务近期连续失败，本轮直接转人工，不再重试。
            state["terminal_action"] = TERMINAL_HANDOFF
            state["handoff_reason"] = "circuit_breaker_open"
            return state

        # 成本上限（需求 P-7）：防止一次异常循环把账单打穿。
        if state.get("accumulated_cost_usd", 0) > settings.max_cost_per_run_usd:
            state["terminal_action"] = TERMINAL_HANDOFF
            state["handoff_reason"] = "cost_ceiling_exceeded"
            return state

        if not self.gateway.is_configured():
            # 未配置模型密钥时的确定性桩回复：有证据就引用第一条，没有就建议转人工。
            # 目的是让本地开发和 CI 不依赖外部服务也能跑通整条链路。
            evidence = state.get("evidence", [])
            if evidence:
                cite = f" [KB-{evidence[0].get('id')}]"
                state["reply_text"] = (
                    f"Based on our knowledge: {evidence[0].get('text', '')[:120]}{cite}"
                )
            else:
                state["reply_text"] = (
                    "I'm not certain about that. Let me connect you with a human agent."
                )
            breaker.record_success()
            state["steps"] = state.get("steps", 0) + 1
            return state

        try:
            import time

            started = time.perf_counter()
            from kf_agent.tools import tool_schemas

            tools = tool_schemas(self.effective_tool_names()) or None
            # 把本次生成挂到产生它的提示词版本上，便于按版本回看效果差异。
            prompt = state.get("langfuse_prompt")
            try:
                response = await self.gateway.acomplete(
                    state["messages"], tools=tools, prompt=prompt
                ) if tools else await self.gateway.acomplete(
                    state["messages"], prompt=prompt
                )
            except Exception:
                # 部分模型服务不支持函数调用协议，会直接报错。
                # 这里退一步去掉 tools 重试一次，宁可降级为纯文本问答，也不要整轮失败。
                if not tools:
                    raise
                response = await self.gateway.acomplete(
                    state["messages"], prompt=prompt
                )
                tools = None

            state["reply_text"] = response.content or ""
            # 累计成本与 token，供本轮的成本阈值判断与可观测性统计使用。
            usage: LLMUsage = response.usage
            state["accumulated_cost_usd"] = state.get("accumulated_cost_usd", 0) + usage.cost_usd
            state["steps"] = state.get("steps", 0) + 1
            state["prompt_tokens"] = state.get("prompt_tokens", 0) + usage.prompt_tokens
            state["completion_tokens"] = state.get("completion_tokens", 0) + usage.completion_tokens
            breaker.record_success()

            calls = response.tool_calls
            if calls:
                state["pending_tool_calls"] = calls
                # 必须把"助手发起工具调用"这一条消息回填进历史。
                # OpenAI 兼容协议要求 tool 消息严格对应一条前置的 assistant.tool_calls，
                # 缺了这条，下一轮请求会被服务端判为非法消息序列。
                state.setdefault("messages", []).append(
                    {
                        "role": "assistant",
                        "content": state["reply_text"] or "",
                        "tool_calls": [
                            {
                                "id": c["id"],
                                "type": "function",
                                "function": {"name": c["name"], "arguments": c["arguments"]},
                            }
                            for c in calls
                        ],
                    }
                )
            else:
                state["pending_tool_calls"] = []

            await self._audit_step(
                state,
                "llm_call",
                output=state.get("reply_text", "")[:500],
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        except Exception:
            # 失败分级处理：连续失败到阈值才转人工，偶发失败走兜底话术，
            # 让客户至少拿到一句可读的回应，而不是空白或 500。
            breaker.record_failure()
            if breaker.is_open:
                state["terminal_action"] = TERMINAL_HANDOFF
                state["handoff_reason"] = "llm_circuit_open"
            else:
                state["terminal_action"] = TERMINAL_FALLBACK
                state["validation_reason"] = "llm_call_failed"
        return state

    def route(self, state: AgentState) -> str:
        """模型返回后的条件路由，决定这一轮往哪走。

        判定顺序有讲究，不可随意调换：
        1. 已有终态（转人工/待确认/报错）直接沿用，不再二次决策；
        2. 强信号意图（明确要转人工、投诉）走规则快车道，不等模型输出；
        3. 模型在正文里写了 HANDOFF: 前缀，说明它主动请求转接；
        4. 有工具调用意图则进入工具分支，但要先检查步数上限；
        5. 都没有则进入输出校验。
        """
        terminal = state.get("terminal_action")
        if terminal in (TERMINAL_HANDOFF, TERMINAL_HITL, TERMINAL_ERROR):
            return terminal

        # 规则快车道：这两类意图不依赖模型判断，避免模型"热心过头"继续硬答。
        if state.get("intent") in ("handoff_request", "complaint"):
            state["handoff_reason"] = f"intent_{state['intent']}"
            state["terminal_action"] = TERMINAL_HANDOFF
            return TERMINAL_HANDOFF

        text = state.get("reply_text", "")

        # 模型显式请求转接：约定以 HANDOFF: 开头，冒号后是原因，截断到 200 字防刷屏。
        if text.strip().upper().startswith("HANDOFF:"):
            state["handoff_reason"] = text.strip()[8:].strip()[:200]
            state["terminal_action"] = TERMINAL_HANDOFF
            return TERMINAL_HANDOFF

        # 首选路径：模型原生函数调用。
        if state.get("pending_tool_calls"):
            # 步数上限在这里而不是入口处检查，是为了让模型先把最后一步做完，
            # 避免"差一步就能答完"却被硬切断。
            if state.get("steps", 0) >= state.get("max_steps", settings.agent_max_steps):
                state["terminal_action"] = TERMINAL_FALLBACK
                state["validation_reason"] = "max_steps_exceeded"
                return TERMINAL_FALLBACK
            return "tools"

        # 兼容路径：老式文本协议 "TOOL: name {json}"，给不支持函数调用的模型兜底。
        if text.strip().startswith("TOOL:"):
            parsed = self._parse_text_tool_call(text.strip())
            if parsed is None:
                # 文本协议格式错误（JSON 解析失败等）直接兜底，绝不猜测参数去执行。
                state["terminal_action"] = TERMINAL_FALLBACK
                state["validation_reason"] = "malformed_tool_call"
                return TERMINAL_FALLBACK
            if state.get("steps", 0) >= state.get("max_steps", settings.agent_max_steps):
                state["terminal_action"] = TERMINAL_FALLBACK
                state["validation_reason"] = "max_steps_exceeded"
                return TERMINAL_FALLBACK
            state["pending_tool_calls"] = [parsed]
            return "tools"

        return "validate"

    @staticmethod
    def _parse_text_tool_call(text: str) -> dict[str, Any] | None:
        """把 ``TOOL: name {"arg": 1}`` 解析成统一的调用结构。

        注意这里只做 JSON 合法性校验，不校验参数语义——语义校验由工具层负责。
        解析失败返回 None，由调用方决定兜底，不做任何容错猜测。
        """
        import json as _json

        body = text[5:].strip()
        if not body:
            return None
        name, _, raw_args = body.partition(" ")
        raw_args = raw_args.strip() or "{}"
        try:
            _json.loads(raw_args)
        except _json.JSONDecodeError:
            return None
        # 用内容哈希生成稳定的伪 id，保证同一段文本重复出现时能命中幂等缓存。
        return {"id": f"text_{abs(hash(body)) % 10**8}", "name": name, "arguments": raw_args}

    def validate_output(self, state: AgentState) -> AgentState:
        """输出校验闸门：拦截引用幻觉，一票否决。

        核心校验是"回复里引用的 [KB-x] 必须真实存在于本轮检索证据中"。
        模型编造一个不存在的知识编号是客服场景最危险的错误之一——客户会当真。
        """
        evidence = state.get("evidence", [])
        evidence_ids = [str(e.get("id")) for e in evidence]
        # 只有"本来打算基于知识库作答"时才强制要求引用。
        # 完全没有证据的场景已在提示词里要求模型主动转人工，允许它给出兜底话术。
        knowledge_required = bool(evidence)
        result: ValidationResult = validate_output(
            state.get("reply_text", ""),
            evidence_ids,
            knowledge_required=knowledge_required,
        )
        # 无论哪种失败都走兜底：客服场景宁可不答，也不能答错。
        if not result.valid:
            if result.requires_fallback or result.reason == "citation_hallucination":
                state["terminal_action"] = TERMINAL_FALLBACK
                state["validation_reason"] = result.reason
            else:
                state["terminal_action"] = TERMINAL_FALLBACK
                state["validation_reason"] = result.reason
        return state

    @observe(name="agent.tools")
    async def execute_tools(self, state: AgentState) -> AgentState:
        """执行本轮待处理的工具调用，全部经过受治理的分发器。

        "受治理"指三层依次生效：注册表校验工具是否存在、PolicyGuard 判定是否
        允许执行与是否需要确认、分发器负责幂等与结果封装。模型永远拿到的是
        分发器的返回值，而不是原始工具函数的抛错。

        失败不致命：工具报错会作为 tool 消息喂回模型，让模型自己决定换个说法
        或改走转人工。这比直接终止轮次对客户更友好。
        """
        from kf_agent.tools import (
            STATUS_CONFIRM,
            STATUS_OK,
            STATUS_REPLAYED,
            AuditWriter,
            ToolContext,
            ToolDispatcher,
        )

        calls = state.get("pending_tool_calls", [])
        if not calls:
            return state

        # 没有外部注入审计器时，按需用当前数据库会话临时构造一个。
        audit = self.audit or (
            AuditWriter(self.session) if self.session is not None else None
        )
        dispatcher = ToolDispatcher(
            session=self.session, guard=self.guard, audit=audit
        )

        for call in calls:
            # 幂等键由"本轮运行 id + 本次调用 id"组成：
            # 同一轮里同一个调用重放不会重复落库，不同轮之间则互不影响。
            ctx = ToolContext(
                conversation_id=state.get("conversation_id", 0),
                customer_id=state.get("customer_id"),
                agent_run_id=state.get("audit_run_id"),
                idempotency_key=(
                    f"run{state.get('audit_run_id')}:{call.get('id')}"
                    if state.get("audit_run_id")
                    else None
                ),
                allowed_tools=self.effective_tool_names(),
                session=self.session,
            )
            # 每次工具调用单独开一个 span，结束时间与耗时才可归因。
            with span_scope(
                f"tool.{call.get('name', 'unknown')}"[:100],
                input={"arguments": call.get("arguments")},
                metadata={"conversationId": state.get("conversation_id", 0)},
            ) as tool_span:
                execution = await dispatcher.execute(
                    call.get("name", ""),
                    call.get("arguments", "{}"),
                    ctx,
                    agent_run_id=state.get("audit_run_id"),
                )
                end_span(
                    tool_span,
                    output={
                        "status": execution.status,
                        "risk": execution.risk_level,
                        "durationMs": execution.duration_ms,
                        "content": str(execution.content or "")[:1000],
                    },
                )

            state.setdefault("tool_calls", []).append(
                {
                    "name": execution.tool,
                    "status": execution.status,
                    "risk": execution.risk_level,
                    "args": call.get("arguments"),
                    "result": execution.content,
                    "durationMs": execution.duration_ms,
                }
            )

            # 写类工具命中人工确认（需求 P-14）：把整轮挂起，落一个检查点，
            # 立刻返回，不再继续执行后续调用——因为后面的调用可能依赖这次写入的结果。
            if execution.status == STATUS_CONFIRM:
                prompt = execution.confirmation_prompt or execution.content
                state["terminal_action"] = TERMINAL_HITL
                state["hitl_pending_tool"] = execution.tool
                state["hitl_pending_args"] = call.get("arguments")
                state["reply_text"] = prompt
                if self.session is not None:
                    from kf_agent.agent.hitl import HITLService

                    with span_scope(
                        "hitl.checkpoint",
                        input={"tool": execution.tool, "arguments": call.get("arguments")},
                        metadata={"conversationId": state.get("conversation_id", 0)},
                    ) as hitl_span:
                        checkpoint = await HITLService(self.session).create_checkpoint(
                            conversation_id=state.get("conversation_id", 0),
                            agent_run_id=state.get("audit_run_id"),
                            source_message_id=state.get("message_id"),
                            tool_name=execution.tool,
                            tool_args=call.get("arguments", {}),
                            check_point_data={"call_id": call.get("id")},
                        )
                        state["hitl_checkpoint_id"] = checkpoint.checkpoint_id
                        end_span(
                            hitl_span,
                            output={
                                "checkpointId": checkpoint.checkpoint_id,
                                "tool": execution.tool,
                            },
                        )
                    update_current_trace(
                        metadata={
                            "hitlPendingTool": execution.tool,
                            "hitlCheckpointId": state.get("hitl_checkpoint_id"),
                        }
                    )
                await self._audit_step(
                    state, "tool_confirmation", status="pending", output=prompt
                )
                return state

            state.setdefault("tool_results", []).append(
                {"tool": execution.tool, "status": execution.status, "content": execution.content}
            )
            # 把工具结果作为 tool 消息喂回，模型下一轮才能基于真实数据作答。
            state.setdefault("messages", []).append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id"),
                    "name": execution.tool,
                    "content": execution.content,
                }
            )
            # 工具自身表示"要转人工"时，本轮直接结束，不再给模型反转的机会。
            if execution.ok and isinstance(execution.result, dict) and execution.result.get("handoff"):
                state["handoff_reason"] = str(execution.result.get("reason", "tool_handoff"))[:200]
                state["terminal_action"] = TERMINAL_HANDOFF
                state["pending_tool_calls"] = []
                return state

            # 非成功态（失败/被拒/限流）记录下来，但继续循环把错误交还给模型。
            if execution.status not in (STATUS_OK, STATUS_REPLAYED):
                state.setdefault("tool_errors", []).append(execution.error or execution.status)

        state["pending_tool_calls"] = []
        return state

    def fallback(self, state: AgentState) -> AgentState:
        """兜底话术：承认不知道，并主动给出转人工的出口（需求 P-4）。

        两种措辞按"本轮是否有证据"区分：有证据说明是"证据不足以支撑结论"，
        无证据说明是"压根没查到"。措辞差异会影响客户对系统的信任预期。
        """
        reason = state.get("validation_reason", "")
        if state.get("evidence"):
            state["reply_text"] = (
                "I couldn't verify enough information to answer confidently. "
                "Let me connect you with a human agent."
            )
        else:
            state["reply_text"] = (
                "I don't have a reliable answer right now. "
                "Would you like me to connect you with a human agent?"
            )
        if reason == "citation_hallucination":
            state["terminal_action"] = TERMINAL_FALLBACK
        return state

    @observe(name="agent.run")
    async def run(
        self,
        state: AgentState,
        sse: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[AgentState, list[str]]:
        """跑完整张图，返回（最终状态, SSE 事件列表）。

        主循环由 LangGraph ``StateGraph`` 编排，语义与旧的手写 ``while True``
        完全等价。业务节点原地 mutate 同一个 AgentState；为避免 LangGraph 按
        TypedDict channel 拆分时丢失"初始 state 里没有的键"（如 terminal_action），
        图 state 用一个单一容器 ``data`` 持有整个 AgentState 对象。SSE 事件由
        节点包装函数按原顺序收集。``cancelled`` 仍在每个节点前轮询：员工抢接后
        立刻停止、清空回复、标记 interrupted。
        """
        events: list[str] = []

        def interrupted() -> bool:
            return cancelled is not None and bool(cancelled())

        def stop_for_interrupt(s: AgentState) -> None:
            # 清空回复文本是刻意的：调用方靠"文本为空 + interrupted 终态"
            # 判断不该把这条消息落库。
            s["reply_text"] = ""
            s["terminal_action"] = TERMINAL_INTERRUPTED
            events.append(
                sse_format(
                    SSEEvent.DONE,
                    {"message_id": s.get("message_id"), "interrupted": True},
                )
            )

        # 单一容器 state（模块级 _RunState），保住原地 mutate 的所有键。

        # ── 节点包装：在业务方法前后插入抢占检查与 SSE 事件收集 ──────────
        async def n_prepare(w: _RunState) -> _RunState:
            s = w["data"]
            # 外层 services.stream_agent_reply 已先调过一次 prepare_turn，
            # 这里靠 "if not intent" 幂等跳过，不重复计费（行为与旧实现一致）。
            await self.prepare_turn(s)
            return {"data": s}

        async def n_call_llm(w: _RunState) -> _RunState:
            s = w["data"]
            if interrupted():
                stop_for_interrupt(s)
                return {"data": s}
            await self.call_llm(s)
            if interrupted():
                # 模型调用无法中途取消，只能在返回后丢弃结果。
                stop_for_interrupt(s)
            return {"data": s}

        async def n_tools(w: _RunState) -> _RunState:
            s = w["data"]
            # 用执行前后的 tool_calls 长度差定位"本轮新增的调用"，
            # 精确推送 SSE，不重复播报历史调用。
            before = len(s.get("tool_calls", []))
            await self.execute_tools(s)
            for record in s.get("tool_calls", [])[before:]:
                events.append(
                    sse_format(
                        SSEEvent.TOOL_CALL,
                        {
                            "tool": record.get("name"),
                            "risk": record.get("risk"),
                            "status": record.get("status"),
                        },
                    )
                )
                events.append(
                    sse_format(
                        SSEEvent.TOOL_RESULT,
                        {
                            "tool": record.get("name"),
                            "content": record.get("result"),
                            "duration_ms": record.get("durationMs"),
                        },
                    )
                )
            return {"data": s}

        async def n_validate(w: _RunState) -> _RunState:
            s = w["data"]
            if interrupted():
                stop_for_interrupt(s)
                return {"data": s}
            self.validate_output(s)
            if s.get("terminal_action") == TERMINAL_FALLBACK:
                self.fallback(s)
                events.append(
                    sse_format(SSEEvent.FALLBACK, {"reason": s.get("validation_reason", "")})
                )
                events.append(sse_format(SSEEvent.TOKEN, {"content": s["reply_text"]}))
            else:
                # 正常收尾：先推正文再推结束标记，前端据此关闭流。
                events.append(sse_format(SSEEvent.TOKEN, {"content": s.get("reply_text", "")}))
                events.append(sse_format(SSEEvent.DONE, {"message_id": s.get("message_id")}))
                s["terminal_action"] = TERMINAL_REPLY
            return {"data": s}

        def route_from_llm(w: _RunState) -> str:
            """条件边：复用既有 route() 判定，并把终态归一到节点名。"""
            s = w["data"]
            if s.get("terminal_action") == TERMINAL_INTERRUPTED:
                return "finish"
            decision = self.route(s)
            if decision == "tools":
                return "tools"
            if decision == TERMINAL_HANDOFF:
                events.append(
                    sse_format(SSEEvent.HANDOFF, {"reason": s.get("handoff_reason", "")})
                )
                return "finish"
            if decision in (TERMINAL_HITL, TERMINAL_ERROR):
                events.append(sse_format(SSEEvent.ERROR, {"reason": decision}))
                return "finish"
            return "validate"

        def route_from_tools(w: _RunState) -> str:
            """工具执行后：HITL / 转人工立即收尾，否则回环再调模型。"""
            s = w["data"]
            terminal = s.get("terminal_action")
            if terminal == TERMINAL_HITL:
                # 待确认不是结束，是一轮交互的中场：把确认话术作为正文推给客户，
                # 并用 pending_confirmation 标记让前端渲染"确认"按钮。
                events.append(
                    sse_format(
                        SSEEvent.HITL_PENDING,
                        {
                            "checkpoint_id": s.get("hitl_checkpoint_id"),
                            "tool": s.get("hitl_pending_tool"),
                            "prompt": s.get("reply_text", ""),
                        },
                    )
                )
                events.append(sse_format(SSEEvent.TOKEN, {"content": s.get("reply_text", "")}))
                events.append(
                    sse_format(
                        SSEEvent.DONE,
                        {"message_id": s.get("message_id"), "pending_confirmation": True},
                    )
                )
                return "finish"
            if terminal == TERMINAL_HANDOFF:
                events.append(
                    sse_format(SSEEvent.HANDOFF, {"reason": s.get("handoff_reason", "")})
                )
                return "finish"
            if terminal == TERMINAL_INTERRUPTED:
                return "finish"
            return "loop"

        # ── 组装图：结构即旧的拓扑，条件边即旧的 route() ────────────────
        builder = StateGraph(_RunState)
        builder.add_node("prepare", n_prepare)
        builder.add_node("llm", n_call_llm)
        builder.add_node("tools", n_tools)
        builder.add_node("validate", n_validate)
        builder.add_edge(START, "prepare")
        builder.add_edge("prepare", "llm")
        builder.add_conditional_edges(
            "llm", route_from_llm, {"tools": "tools", "validate": "validate", "finish": END}
        )
        builder.add_conditional_edges(
            "tools", route_from_tools, {"loop": "llm", "finish": END}
        )
        builder.add_edge("validate", END)
        # 不配 checkpointer：state 内含 CircuitBreaker / Session 等不可序列化对象。
        graph = builder.compile()

        # 每轮新建图实例，事件列表随本次调用闭包捕获，天然线程安全。
        await graph.ainvoke({"data": state})
        return state, events
