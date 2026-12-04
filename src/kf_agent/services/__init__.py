"""AI 回复服务（里程碑 M2）：以流式方式为客户消息产出回复。

M2 的范围是用 SSE 流式打通真实的模型调用链路；意图识别（M4）、LangGraph
主循环（M3）、记忆（M4）在后续里程碑逐步接入。未配置模型服务密钥时会走一段
确定性的模拟流，让整条链路在没有外部凭据的情况下也能端到端联调。

本模块是"图"与"HTTP/SSE 边界"之间的薄适配层：负责把一次请求翻译成
``AgentGraph`` 的一次运行，再把图产生的事件原样转发给客户端，并把运行结果
落到审计表与链路追踪上。它不承载业务判断，判断都在图里。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING

from kf_agent.agent.graph import AgentGraph
from kf_agent.infra.observability import current_trace_id, score_trace, traced_turn
from kf_agent.llm import gateway
from kf_agent.llm.events import SSEEvent, sse_format
from kf_agent.models.conversation import Conversation

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


# 注意：这是运行时喂给模型的指令文本，属于行为契约，必须保持英文原文，
# 翻译会改变模型输出。
SYSTEM_PROMPT = """You are a professional customer-support assistant.
Answer concisely and accurately. If you do not have enough information, say so
and offer to connect the customer with a human agent. Never invent facts."""


def build_messages(conversation: Conversation | None, user_content: str) -> list[dict[str, str]]:
    """拼装发给模型的消息数组（M2 阶段最小实现；M6 会扩展上下文来源）。"""
    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    if conversation and conversation.last_message_summary:
        messages.append(
            {
                "role": "system",
                "content": f"Conversation context: {conversation.last_message_summary}",
            }
        )
    messages.append({"role": "user", "content": user_content})
    return messages


async def stream_ai_reply(
    user_content: str,
    conversation: Conversation | None = None,
) -> AsyncIterator[str]:
    """就一条客户消息产出格式化的 SSE 事件流。

    事件顺序约定：若干 token 事件 -> done。出错时先发 error 再发 done，
    保证客户端总能收到明确的收尾信号，不会一直等待流结束。
    """
    messages = build_messages(conversation, user_content)

    if not gateway.is_configured():
        # 无密钥时的确定性模拟，供本地开发与测试使用。
        async for event in _mock_stream(user_content):
            yield event
        return

    try:
        full_reply: list[str] = []
        async for delta in gateway.astream(messages):
            full_reply.append(delta)
            yield sse_format(SSEEvent.TOKEN, {"content": delta})
        # M3 起回复改由图统一落库；M2 这里只在 done 事件里回带完整文本。
        yield sse_format(SSEEvent.DONE, {"message_id": None, "text": "".join(full_reply)})
    except Exception:
        # 绝不把原始异常暴露给客户端（需求 P-7）：堆栈里可能带内部地址或密钥片段。
        yield sse_format(
            SSEEvent.ERROR,
            {"code": 300500, "message": "AI service temporarily unavailable"},
        )
        yield sse_format(SSEEvent.DONE, {"message_id": None, "aborted": True})


async def _mock_stream(user_content: str) -> AsyncIterator[str]:
    """未配置模型密钥时使用的确定性流式模拟。

    刻意"按空格切词"逐段推送，是为了让前端与 SSE 解析器能真实地经历增量到达，
    而不是一次性拿到整段文本。
    """
    reply = f"Thanks for your message: {user_content[:80]}"
    for token in reply.split(" "):
        yield sse_format(SSEEvent.TOKEN, {"content": token + " "})
    yield sse_format(SSEEvent.DONE, {"message_id": None, "text": reply, "mock": True})


def _turn_trace_metadata(arguments: dict) -> dict:
    """提取运维在 Langfuse 里定位某轮对话所需的标识集合。

    这些字段直接来自入参，不做查询补全——追踪元数据必须是"便宜且必然可得"的，
    否则埋点本身就会成为故障点。
    """
    return {
        "conversationId": arguments.get("conversation_id") or 0,
        "messageId": arguments.get("message_id") or 0,
        "customerId": arguments.get("customer_id") or 0,
        "aiAgentId": arguments.get("ai_agent_id") or 0,
        "agentRevisionId": arguments.get("agent_revision_id") or 0,
        "workflowRunId": arguments.get("workflow_run_id") or 0,
    }


def _score_citation_validity(trace_id: str, final: dict, status: str) -> None:
    """把 P-4 的引用校验闸门结果转成可在 Langfuse 里查询的分数。

    ``kf.citation_valid = 0`` 表示回复引用了从未被召回的知识（一票否决）。
    没有产出回复、或在进入校验前就失败的轮次不打分而不是打 0——
    把"没机会校验"与"校验不通过"混为一谈，会让引用幻觉率被严重高估。
    """
    reason = str(final.get("validation_reason") or "")
    if reason == "citation_hallucination":
        score_trace(
            trace_id,
            "kf.citation_valid",
            0.0,
            comment="reply cited knowledge that was never retrieved",
        )
    elif final.get("reply_text") and status != "failed":
        score_trace(trace_id, "kf.citation_valid", 1.0, comment=reason or "citations verified")


@traced_turn("agent_turn", metadata_from=_turn_trace_metadata)
async def stream_agent_reply(
    user_content: str,
    conversation_id: int = 0,
    message_id: int = 0,
    customer_id: int | None = None,
    evidence: list[dict] | None = None,
    session: AsyncSession | None = None,
    ai_agent_id: int = 0,
    agent_revision_id: int = 0,
    tool_policy: str | dict | None = None,
    outcome: dict | None = None,
    workflow_run_id: int = 0,
    cancelled: Callable[[], bool] | None = None,
    skill_ids: str | int | list | None = None,
    skill_instruction: str = "",
    tool_names: list[str] | None = None,
    allowed_mcp_tools: str | None = None,
) -> AsyncIterator[str]:
    """通过完整的 ``AgentGraph`` 流式产出回复（M3+M4+M11）。

    先发一个 intent 事件（让客户端看到本次意图判定），随后转发图产生的
    工具调用/正文/转人工/兜底/结束等事件。只要传入了数据库会话，本次运行
    就会审计到 ``t_agent_run`` / ``t_agent_step`` / ``t_agent_tool_call``。

    ``skill_ids`` 会把智能体绑定的技能解析成提示词片段；若技能声明了工具，
    还会收窄为 ``tool_names`` 白名单。这样后台配置的技能才真正影响回答方式，
    而不只是数据库里的一行记录。
    """
    import time

    from kf_agent.agent.skills import (
        build_skill_instruction,
        load_skills,
        skill_tool_whitelist,
    )
    from kf_agent.tools import AuditWriter

    # 技能只有在有数据库会话时才能展开；无会话（如纯流式联调）时静默跳过。
    skills: list[dict] = []
    if skill_ids and session is not None:
        skills = await load_skills(session, skill_ids)
        if skills:
            # 调用方已传入的指令/白名单优先，技能只做兜底填充，避免覆盖显式配置。
            skill_instruction = skill_instruction or build_skill_instruction(skills)
            tool_names = tool_names or skill_tool_whitelist(skills)

    # 把智能体配置的 MCP 远程工具动态注册进工具注册表，使 AI 能像内置工具一样调用。
    # 注册出的工具走与内置工具相同的分发路径（策略/确认/幂等/脱敏/审计）。
    mcp_tool_names: list[str] = []
    if allowed_mcp_tools and session is not None:
        from kf_agent.tools.mcp import register_mcp_tools

        mcp_tool_names = await register_mcp_tools(session, allowed_mcp_tools)
    if mcp_tool_names:
        # MCP 工具是"额外允许"的，与技能白名单取并集，去重保序。
        tool_names = list(dict.fromkeys((tool_names or []) + mcp_tool_names))

    started = time.perf_counter()
    graph = AgentGraph(
        gateway=gateway,
        session=session,
        tool_policy=tool_policy,
        tool_names=tool_names,
        skill_instruction=skill_instruction,
    )
    state = graph.initial_state(
        user_content,
        conversation_id=conversation_id,
        message_id=message_id,
        customer_id=customer_id,
        evidence=evidence or [],
    )

    audit = AuditWriter(session) if session is not None else None
    if audit is not None:
        state["audit_run_id"] = await audit.start_run(
            conversation_id=conversation_id,
            ai_agent_id=ai_agent_id,
            agent_revision_id=agent_revision_id,
            source_message_id=message_id,
            workflow_run_id=workflow_run_id or None,
        )
    graph.audit = audit

    # 绑定技能是运行过程中的真实步骤，而非单纯的提示词文本：
    # 单独记一步，审计里才能看出"本轮用了哪些技能、各自贡献了什么"。
    if skills and audit is not None and state.get("audit_run_id"):
        for index, skill in enumerate(skills, start=1):
            await audit.record_step(
                state["audit_run_id"],
                step_index=index,
                step_type="skill",
                step_code=f"skill:{skill.get('id')}",
                input_preview={"skillId": skill.get("id"), "name": skill.get("name", "")},
                output_preview={
                    "instruction": str(skill.get("instruction") or "")[:500],
                    "toolWhitelist": skill.get("toolWhitelist") or [],
                },
            )

    # 先跑 prepare_turn 拿到意图分类，才能立刻向客户端推送 intent 事件。
    state = await graph.prepare_turn(state)
    yield sse_format(
        SSEEvent.INTENT,
        {"intent": state.get("intent"), "confidence": state.get("intent_confidence", 0)},
    )
    if state.get("evidence"):
        yield sse_format(
            SSEEvent.EVIDENCE,
            {"items": [{"id": e.get("id"), "score": e.get("score")} for e in state["evidence"][:8]]},
        )

    status = "succeeded"
    try:
        final, events = await graph.run(state, cancelled=cancelled)
        for event in events:
            yield event
        # 用嵌套三元把终态映射成审计状态；顺序即优先级。
        status = (
            "cancelled"
            if final.get("terminal_action") == "interrupted"
            else "handoff"
            if final.get("terminal_action") == "handoff"
            else "pending_confirmation"
            if final.get("terminal_action") == "hitl_pending"
            else "succeeded"
        )
    except Exception:  # noqa: BLE001 - 绝不把堆栈泄漏给访客
        status = "failed"
        final = state
        yield sse_format(
            SSEEvent.ERROR,
            {"code": 300500, "message": "AI service temporarily unavailable"},
        )
        yield sse_format(SSEEvent.DONE, {"message_id": message_id, "aborted": True})

    # 此时外层追踪尚未关闭，trace id 仍可取；落库后运行记录才能关联到 Langfuse 链路。
    trace_id = current_trace_id()

    if audit is not None:
        await audit.finish_run(
            state.get("audit_run_id"),
            status=status,
            terminal_action=final.get("terminal_action"),
            reply_text=final.get("reply_text"),
            handoff_reason=final.get("handoff_reason"),
            validation_result=final.get("validation_reason"),
            prompt_tokens=final.get("prompt_tokens", 0),
            completion_tokens=final.get("completion_tokens", 0),
            cost_usd=final.get("accumulated_cost_usd", 0.0),
            latency_ms=int((time.perf_counter() - started) * 1000),
            tool_call_count=len(final.get("tool_calls", [])),
            error_message=final.get("validation_reason") if status == "failed" else None,
            trace_id=trace_id,
        )

    # outcome 是调用方传入的空字典，用于把本轮结果回传给落库/路由逻辑。
    if outcome is not None:
        outcome.update(
            {
                "reply_text": final.get("reply_text", ""),
                "terminal_action": final.get("terminal_action", "reply"),
                "handoff_reason": final.get("handoff_reason", ""),
                "intent": final.get("intent"),
                "tool_calls": final.get("tool_calls", []),
                "checkpoint_id": final.get("hitl_checkpoint_id"),
                "status": status,
                "workflow_run_id": workflow_run_id,
                "audit_run_id": state.get("audit_run_id"),
                "prompt_tokens": final.get("prompt_tokens", 0),
                "completion_tokens": final.get("completion_tokens", 0),
            }
        )

    _score_citation_validity(trace_id, final, status)

    # 清理本轮动态注册的 MCP 工具，防止跨智能体泄漏到后续轮次。
    if mcp_tool_names:
        from kf_agent.tools.mcp import unregister_mcp_tools

        unregister_mcp_tools(mcp_tool_names)
