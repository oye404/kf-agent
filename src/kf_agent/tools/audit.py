"""审计写入器：记录智能体运行、执行步骤与工具调用（对应 SPEC 07 审计章节）。

唯一铁律：**审计写入绝不能影响客户回复**。

因此每次写入都包在独立保存点（savepoint）里，失败只记一条 warning 日志然后吞掉。
写入成功返回行 id，失败返回 ``None``——调用方不需要处理异常，也就不会因为
"日志没写进去"而让一条本该发出的回复发不出去。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from kf_agent.middleware.pii import redact_pii
from kf_agent.models.agent import AgentRun, AgentStep, AgentToolCall

logger = logging.getLogger(__name__)

# 预览字段的长度上限：审计是给人看的，存全量正文既浪费空间也放大泄露风险。
_PREVIEW_LIMIT = 1000


def _now() -> datetime:
    """取当前时间并去掉时区信息——数据库列是不带时区的 timestamp。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _preview(value: Any, limit: int = _PREVIEW_LIMIT) -> str:
    """把任意值转成脱敏并截断的预览文本。

    注意脱敏在截断之前：反过来的话截断点可能正好切在身份证号中间，
    脱敏规则就匹配不上了。
    """
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = redact_pii(text)
    return text[:limit]


class AuditWriter:
    """持久化一次智能体运行的完整轨迹。"""

    def __init__(self, session: Any) -> None:
        self.session = session

    async def _flush(self, obj: Any) -> Any:
        """在保存点内写入一条记录，失败则吞掉异常返回 None。

        用保存点而不是直接 add+flush，是因为审计失败不应该连带回滚
        业务侧的整个事务（那会导致一条正常回复也发不出去）。
        """
        if self.session is None:
            return None
        try:
            async with self.session.begin_nested():
                self.session.add(obj)
                await self.session.flush()
            return obj
        except Exception as exc:  # pragma: no cover - 纯防御性分支
            logger.warning("audit write failed: %s", exc)
            return None

    async def start_run(
        self,
        conversation_id: int = 0,
        ai_agent_id: int = 0,
        agent_revision_id: int = 0,
        source_message_id: int = 0,
        workflow_run_id: int | None = None,
    ) -> int | None:
        """开启一次运行记录，返回运行 id。

        这个 id 是后续步骤、工具调用、幂等键的挂载点，也是"这轮到底发生了什么"
        的唯一线索。
        """
        run = AgentRun(
            conversation_id=conversation_id,
            ai_agent_id=ai_agent_id,
            agent_revision_id=agent_revision_id,
            source_message_id=source_message_id,
            workflow_run_id=workflow_run_id,
            status="running",
            started_at=_now(),
            created_at=_now(),
            updated_at=_now(),
        )
        saved = await self._flush(run)
        return getattr(saved, "id", None)

    async def record_step(
        self,
        agent_run_id: int | None,
        step_index: int,
        step_type: str,
        status: str = "succeeded",
        step_code: str = "",
        input_preview: Any = None,
        output_preview: Any = None,
        error_message: str | None = None,
        duration_ms: int = 0,
    ) -> int | None:
        """记录一个执行步骤（一次模型调用、一次工具确认等）。

        没有运行 id 时直接放弃：挂在空中的步骤记录无法归属，存了也没用。
        """
        if not agent_run_id:
            return None
        step = AgentStep(
            agent_run_id=agent_run_id,
            step_index=step_index,
            step_type=step_type,
            step_code=step_code or step_type,
            status=status,
            input_preview=_preview(input_preview),
            output_preview=_preview(output_preview),
            error_message=_preview(error_message) if error_message else None,
            duration_ms=duration_ms,
            started_at=_now(),
            ended_at=_now(),
            created_at=_now(),
        )
        saved = await self._flush(step)
        return getattr(saved, "id", None)

    async def record_tool_call(
        self,
        agent_run_id: int | None,
        tool_code: str,
        risk_level: str = "read_only",
        require_confirm: bool = False,
        status: str = "succeeded",
        arguments: Any = None,
        result: Any = None,
        error_message: str | None = None,
        duration_ms: int = 0,
        idempotency_key: str | None = None,
        agent_step_id: int | None = None,
    ) -> int | None:
        """记录一次工具调用，无论成功、失败、被拒还是待确认都要留痕。

        幂等键字段有 128 字符长度限制，这里提前截断，避免一次超长键
        把整条审计写入打挂。
        """
        if not agent_run_id:
            return None
        call = AgentToolCall(
            agent_run_id=agent_run_id,
            agent_step_id=agent_step_id,
            tool_code=tool_code,
            risk_level=risk_level,
            require_confirm=require_confirm,
            status=status,
            arguments_preview=_preview(arguments),
            result_preview=_preview(result),
            error_message=_preview(error_message) if error_message else None,
            duration_ms=duration_ms,
            idempotency_key=(idempotency_key or "")[:128] or None,
            created_at=_now(),
        )
        saved = await self._flush(call)
        return getattr(saved, "id", None)

    async def finish_run(
        self,
        agent_run_id: int | None,
        status: str = "succeeded",
        terminal_action: str | None = None,
        reply_text: str | None = None,
        handoff_reason: str | None = None,
        validation_result: str | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        latency_ms: int = 0,
        tool_call_count: int = 0,
        error_message: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        """回填运行的最终结果：终态、回复、耗时、费用、调用次数。

        回复正文上限放宽到 4000 字（其余预览字段是 1000），因为排查线上问题时
        经常需要看到完整答复——截太短就失去了复盘的依据。
        """
        if not agent_run_id or self.session is None:
            return
        try:
            from sqlalchemy import select

            async with self.session.begin_nested():
                run = (
                    await self.session.execute(
                        select(AgentRun).where(AgentRun.id == agent_run_id)
                    )
                ).scalar_one_or_none()
                if run is None:
                    # 运行记录可能被运维清理掉了，此时静默返回即可。
                    return
                run.status = status
                run.terminal_action = (terminal_action or "")[:16] or None
                run.reply_text = _preview(reply_text, 4000) if reply_text else None
                run.handoff_reason = _preview(handoff_reason) if handoff_reason else None
                run.validation_result = validation_result
                run.prompt_tokens = prompt_tokens
                run.completion_tokens = completion_tokens
                run.cost_usd = cost_usd
                run.latency_ms = latency_ms
                run.tool_call_count = tool_call_count
                run.error_message = _preview(error_message) if error_message else None
                if trace_id:
                    # 把 Langfuse 追踪 id 存进运行记录：看板可以直接从会话跳到链路，
                    # 不用让运维拿着 conversationId 去追踪系统里翻。
                    run.trace_data = json.dumps(
                        {"langfuseTraceId": trace_id}, ensure_ascii=False
                    )
                run.ended_at = _now()
                run.updated_at = _now()
                await self.session.flush()
        except Exception as exc:  # pragma: no cover - 纯防御性分支
            logger.warning("audit finish_run failed: %s", exc)
