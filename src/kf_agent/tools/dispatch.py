"""工具分发器——模型工具调用的唯一执行路径（对应 SPEC 10）。

固定流程，顺序不可调换：

    查注册表 -> 策略放行判定 -> 风险评估（确认 / 限流 / 幂等）-> 执行（带超时）
    -> 结果脱敏截断 -> 写缓存与审计

为什么顺序重要：策略判定必须在参数校验之前（被禁的工具不该泄露参数错误细节），
幂等查询必须在真正执行之前（否则"防重"就失去意义）。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from kf_agent.tools.audit import AuditWriter
from kf_agent.tools.policy import PolicyGuard
from kf_agent.tools.registry import (
    ToolContext,
    ToolNotFound,
    ToolSpec,
    ToolValidationError,
    get_tool,
    sanitize_tool_result,
    validate_args,
)

# 执行状态，同时作为审计记录里的状态值使用。
STATUS_OK = "succeeded"              # 执行成功
STATUS_CONFIRM = "pending_confirmation"  # 待人工确认，尚未执行
STATUS_DENIED = "denied"             # 被策略拒绝
STATUS_ERROR = "failed"              # 执行失败
STATUS_NOT_FOUND = "not_found"       # 工具未注册
STATUS_REPLAYED = "replayed"         # 命中幂等缓存，直接返回上次结果


@dataclass
class ToolExecution:
    """一次工具执行的完整结果。"""

    tool: str
    status: str
    content: str = ""                        # 已脱敏截断的文本结果，直接回喂模型
    result: Any = None                       # 原始结果对象，供内部逻辑判断使用
    require_confirm: bool = False
    confirmation_prompt: str | None = None   # 需要确认时展示给客户的话术
    risk_level: str = "read_only"
    duration_ms: int = 0
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        # 幂等重放也算成功：对模型来说，拿到正确的历史结果就是成功。
        return self.status in (STATUS_OK, STATUS_REPLAYED)


class ToolDispatcher:
    def __init__(
        self,
        session: Any = None,
        guard: PolicyGuard | None = None,
        audit: AuditWriter | None = None,
    ) -> None:
        self.session = session
        self.guard = guard or PolicyGuard()
        self.audit = audit or (AuditWriter(session) if session is not None else None)

    async def execute(
        self,
        name: str,
        args: dict[str, Any] | str | None,
        ctx: ToolContext,
        agent_run_id: int | None = None,
        confirmed: bool = False,
    ) -> ToolExecution:
        """执行一次工具调用。

        ``confirmed`` 表示"人工已确认过"，此时跳过挂起直接落库。
        这是 HITL 恢复流程的入口——挂起时不算执行，恢复时才算。
        """
        started = time.perf_counter()

        try:
            spec = get_tool(name)
        except ToolNotFound:
            return ToolExecution(
                tool=name,
                status=STATUS_NOT_FOUND,
                content=f"Tool '{name}' is not registered.",
                error="tool_not_found",
            )

        if ctx.session is None:
            ctx.session = self.session

        # --- 第二层：策略与风险判定 -------------------------------------
        raw_args = args if isinstance(args, dict) else {}
        assessment = await self.guard.assess_risk(spec, raw_args)
        if assessment.denied:
            return await self._finish(
                spec, ctx, agent_run_id, started,
                status=STATUS_DENIED,
                content=f"Tool '{name}' denied: {assessment.denied_reason}",
                error=assessment.denied_reason,
                risk=assessment,
            )

        # --- 第一层：参数校验（禁止多余字段）-----------------------------
        try:
            validated = validate_args(spec, args)
        except ToolValidationError as exc:
            return await self._finish(
                spec, ctx, agent_run_id, started,
                status=STATUS_ERROR,
                content=f"Invalid arguments for '{name}': {exc}",
                error=str(exc),
                risk=assessment,
            )

        # 写类工具且尚未确认：挂起，把参数原样带回给调用方去建检查点。
        # 注意这里返回的是"待确认"而不是"失败"，上游据此走 HITL 分支。
        if assessment.requires_confirmation and not confirmed:
            return await self._finish(
                spec, ctx, agent_run_id, started,
                status=STATUS_CONFIRM,
                content=assessment.confirmation_prompt or "",
                require_confirm=True,
                risk=assessment,
                result={"pendingArgs": validated.model_dump()},
            )

        # --- 幂等：只有写类工具需要 -------------------------------------
        # 只读工具重复执行无副作用，加幂等反而会让"再查一次最新状态"失效。
        key = None
        if spec.risk_level.value != "read_only":
            key = self.guard.idempotency_key(name, validated.model_dump(), ctx.idempotency_key)
            cached = await self.guard.check_idempotency(key)
            if cached is not None:
                return ToolExecution(
                    tool=name,
                    status=STATUS_REPLAYED,
                    content=sanitize_tool_result(cached, spec.result_max_bytes),
                    result=cached,
                    risk_level=spec.risk_level.value,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )

        # --- 执行 -------------------------------------------------------
        try:
            if spec.handler is None:
                raise ToolValidationError("tool has no handler")
            # 超时是硬性保护：一个卡住的工具会让客户对着加载动画等下去。
            result = await asyncio.wait_for(
                spec.handler(validated, ctx), timeout=spec.timeout_ms / 1000
            )
        except TimeoutError:
            return await self._finish(
                spec, ctx, agent_run_id, started,
                status=STATUS_ERROR,
                content=f"Tool '{name}' timed out.",
                error="timeout",
                risk=assessment,
            )
        except Exception as exc:  # noqa: BLE001 - 工具故障不能连累整轮对话
            return await self._finish(
                spec, ctx, agent_run_id, started,
                status=STATUS_ERROR,
                content=f"Tool '{name}' failed: {type(exc).__name__}",
                # 错误详情截断到 200 字：既是防日志膨胀，也避免内部实现细节进模型上下文。
                error=str(exc)[:200],
                risk=assessment,
            )

        # 执行成功后才写缓存键。放在前面会导致失败结果被缓存住。
        if key:
            await self.guard.record_call(key, result)

        return await self._finish(
            spec, ctx, agent_run_id, started,
            status=STATUS_OK,
            content=sanitize_tool_result(result, spec.result_max_bytes),
            result=result,
            risk=assessment,
            idempotency_key=key,
        )

    async def _finish(
        self,
        spec: ToolSpec,
        ctx: ToolContext,
        agent_run_id: int | None,
        started: float,
        *,
        status: str,
        content: str,
        result: Any = None,
        error: str | None = None,
        require_confirm: bool = False,
        risk=None,
        idempotency_key: str | None = None,
    ) -> ToolExecution:
        """统一收尾：算耗时、写审计、组装返回结构。

        所有出口都走这里，保证"每一次工具调用都必然留痕"——
        包括被拒绝的、参数错的、超时的。审计缺一条，事后就少一个可追责的环节。
        """
        duration_ms = int((time.perf_counter() - started) * 1000)
        # 待确认场景下参数还没真正执行，从 pendingArgs 里取出来记审计。
        audit_args = result.get("pendingArgs") if isinstance(result, dict) else None
        if self.audit is not None and (agent_run_id or ctx.agent_run_id):
            await self.audit.record_tool_call(
                agent_run_id=agent_run_id or ctx.agent_run_id,
                tool_code=spec.name,
                risk_level=spec.risk_level.value,
                require_confirm=require_confirm or spec.confirm_required,
                status=status,
                arguments=audit_args,
                # 只有成功或重放才记录结果内容，失败时不落库，减少无关噪音。
                result=content if status in (STATUS_OK, STATUS_REPLAYED) else None,
                error_message=error,
                duration_ms=duration_ms,
                idempotency_key=idempotency_key,
            )
        return ToolExecution(
            tool=spec.name,
            status=status,
            content=content,
            result=result,
            require_confirm=require_confirm,
            confirmation_prompt=(risk.confirmation_prompt if risk else None),
            risk_level=spec.risk_level.value,
            duration_ms=duration_ms,
            error=error,
        )


# 导入内置工具模块即完成注册（进程内一次性副作用）。
# 放在文件末尾是为了让上面的类定义先就绪，避免循环导入。
from kf_agent.tools import builtin as _builtin  # noqa: E402,F401
