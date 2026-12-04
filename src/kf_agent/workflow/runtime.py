"""工作流运行时：解析智能体绑定、执行 DAG、落审计记录。

在 agent-desk 里工作流本身就是回复引擎，所以每个 AI 轮次都会留下一条
``t_ai_workflow_run`` 主记录，外加每个访问过的节点各一条
``t_ai_workflow_node_run`` 明细，``/ai-workflow-runs`` 页面渲染的正是这些行。
Python 重写版保留了 ``workflow_run_id`` 这些列却从不写行，结果是运行列表页、
详情弹窗和审计图无论系统做了什么都是空的。

本仓库的回复引擎是 AgentGraph 而非 DAG，因此这里把工作流定位成"回合前的
受审计决策层"：

* run 与 node 审计行始终落库（这正是页面契约所依赖的）；
* ``handoff`` 节点的产出对本轮生效；
* 若工作流产出了 ``final_reply`` 就可用作回复，否则交给 AgentGraph 作答
  （DAG 的节点处理器刻意做得很薄）。

失败模式：绑定缺失时返回 ``None``，调用方据此回落到纯 AgentGraph 路径，
不会因为没配工作流而报错。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.domain.workflow_status import WorkflowRunStatus
from kf_agent.domain.workflow_status import from_result as status_from_result
from kf_agent.models.agent import AIAgent
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.workflow import AIWorkflowNodeRun, AIWorkflowRun
from kf_agent.workflow.executor import (
    WorkflowDef,
    WorkflowResult,
    create_default_executor,
)

#: 资源存储约定。版本各自成行，其 id 因此全局唯一——所以智能体绑定里存的是
#: 版本 id，而不是工作流内部的局部编号。
VERSION_RESOURCE = "ai-workflow-version"
WORKFLOW_RESOURCE = "ai-workflow"


@dataclass
class WorkflowExecution:
    """一个工作流回合的产出。"""

    run_id: int
    status: int
    workflow_id: int
    workflow_version_id: int
    final_reply: str = ""
    handoff: bool = False
    handoff_reason: str = ""
    error: str = ""

    @property
    def failed(self) -> bool:
        return self.status == WorkflowRunStatus.FAILED


def _json(value: str | None, default: Any) -> Any:
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    # 类型不符也退回默认值：数据库里可能残留旧格式，绝不能把脏数据混进后续逻辑。
    return parsed if isinstance(parsed, type(default)) else default


def binding_for(agent: AIAgent | None) -> dict[str, Any] | None:
    """返回智能体上第一个启用的工作流绑定，没有则返回 ``None``。"""
    if agent is None:
        return None
    for binding in _json(agent.workflow_bindings, []):
        if not isinstance(binding, dict):
            continue
        if not binding.get("enabled", True):
            continue
        workflow_id = int(binding.get("workflowId") or 0)
        version_id = int(binding.get("workflowVersionId") or 0)
        # 只要工作流 id 或版本 id 有一个有效就认为绑定可用；两者都空视为无效绑定。
        if workflow_id or version_id:
            return {"workflowId": workflow_id, "workflowVersionId": version_id}
    return None


def to_workflow_def(definition: dict[str, Any], workflow_id: int = 0) -> WorkflowDef:
    """把编辑器的画布定义转换成执行器所需的 DAG 形态。

    画布存的是 ``{nodes: [{id, type, data: {config}}], edges:
    [{sourceNodeID, targetNodeID, sourcePortID}]}``；执行器要的是
    ``{nodes: [{id, type, config}], edges: [{source, target, port}]}``。
    两种字段名并存，是为了兼容新旧两版前端导出的数据。
    """
    nodes: list[dict[str, Any]] = []
    for node in definition.get("nodes") or []:
        # 缺 id 的节点无法被边引用，直接丢弃而不是猜一个 id。
        if not isinstance(node, dict) or not node.get("id"):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        nodes.append(
            {
                "id": str(node["id"]),
                "type": str(node.get("type") or ""),
                "config": dict(data.get("config") or {}),
            }
        )
    edges: list[dict[str, str]] = []
    for edge in definition.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        source = edge.get("sourceNodeID") or edge.get("source")
        target = edge.get("targetNodeID") or edge.get("target")
        # 端点缺失的边是无意义的，跳过。
        if not source or not target:
            continue
        port = edge.get("sourcePortID") or edge.get("port") or ""
        edges.append({"source": str(source), "target": str(target), "port": str(port)})
    return WorkflowDef(id=str(workflow_id), nodes=nodes, edges=edges)


async def resolve_definition(
    session: AsyncSession, workflow_row: DashboardResource, version_id: int
) -> tuple[dict[str, Any], int]:
    """返回要执行的定义及其来源版本 id。

    解析优先级依次是：独立的 ``ai-workflow-version`` 行 -> 旧版内嵌的
    ``versions`` 数组 -> 工作流当前的草稿定义。这样老数据无需迁移也能跑。
    """
    payload = _json(workflow_row.payload, {}) or {}
    if version_id:
        row = await session.get(DashboardResource, version_id)
        if row is not None and row.resource == VERSION_RESOURCE:
            return (_json(row.payload, {}) or {}).get("definition") or {}, version_id
        # 兼容旧数据：版本可能还嵌在工作流的 versions 数组里。
        for version in payload.get("versions") or []:
            if not isinstance(version, dict):
                continue
            if int(version.get("id") or 0) == version_id:
                return version.get("definition") or {}, version_id
    published = int(payload.get("publishedVersionId") or 0)
    definition = payload.get("definition") or payload.get("draftDefinition") or {}
    return definition if isinstance(definition, dict) else {}, published


async def execute_bound_workflow(
    session: AsyncSession,
    *,
    agent: AIAgent | None,
    conversation_id: int = 0,
    message_id: int = 0,
    user_message: str = "",
) -> WorkflowExecution | None:
    """执行智能体绑定的工作流，并落其审计行。

    智能体没有可用绑定时返回 ``None``，调用方据此继续走纯 AgentGraph 路径。
    """
    binding = binding_for(agent)
    if binding is None:
        return None

    # 先按 worklowId 取主资源；取到的若不是工作流类型则视为无效，避免 id 撞到别的资源。
    workflow_row: DashboardResource | None = None
    if binding["workflowId"]:
        workflow_row = await session.get(DashboardResource, binding["workflowId"])
        if workflow_row is not None and workflow_row.resource != WORKFLOW_RESOURCE:
            workflow_row = None
    # 只有版本绑定、没有工作流绑定时，借版本行里的 workflowId 反查主资源。
    if workflow_row is None and binding["workflowVersionId"]:
        version_row = await session.get(DashboardResource, binding["workflowVersionId"])
        if version_row is not None and version_row.resource == VERSION_RESOURCE:
            version_payload = _json(version_row.payload, {}) or {}
            workflow_row = await session.get(
                DashboardResource, int(version_payload.get("workflowId") or 0)
            )
            if workflow_row is not None and workflow_row.resource != WORKFLOW_RESOURCE:
                workflow_row = None
    if workflow_row is None:
        return None

    definition, version_id = await resolve_definition(
        session, workflow_row, binding["workflowVersionId"]
    )
    wf = to_workflow_def(definition, workflow_row.id)

    # 先建 run 主记录并 flush 拿到自增 id，后续节点行才能挂到它上面。
    run = AIWorkflowRun(
        workflow_id=workflow_row.id,
        workflow_version_id=version_id,
        conversation_id=conversation_id,
        ai_agent_id=agent.id if agent is not None else 0,
        message_id=message_id,
        status=WorkflowRunStatus.COMPLETED,
        started_at=datetime.utcnow(),
        definition=json.dumps(definition, ensure_ascii=False, default=str),
    )
    session.add(run)
    await session.flush()

    # trace 以列表收集，执行结束后统一转成节点审计行，避免逐节点反复 flush。
    traces: list[dict[str, Any]] = []
    executor = create_default_executor()
    result: WorkflowResult = await executor.run(
        wf,
        {
            "user_message": user_message,
            "conversation_id": conversation_id,
            "message_id": message_id,
            "ai_agent_id": agent.id if agent is not None else 0,
        },
        trace=traces.append,
    )

    status = status_from_result(result.status, result.error)
    for trace in traces:
        session.add(
            AIWorkflowNodeRun(
                workflow_run_id=run.id,
                # 字段长度按列定义截断，防止超长 id/类型把整行写入搞失败。
                node_id=str(trace.get("nodeId") or "")[:100],
                node_type=str(trace.get("nodeType") or "")[:50],
                status=status_from_result(
                    "failed" if trace.get("status") == "failed" else "completed",
                    str(trace.get("errorMessage") or ""),
                ),
                input_preview=str(trace.get("inputPreview") or ""),
                output_preview=str(trace.get("outputPreview") or ""),
                error_message=str(trace.get("errorMessage") or ""),
                started_at=datetime.utcnow(),
                ended_at=datetime.utcnow(),
                duration_ms=int(trace.get("durationMs") or 0),
                    )
        )

    run.status = status
    run.ended_at = datetime.utcnow()
    run.error_message = result.error or ""
    # 被人工确认打断的运行要额外记录中断类型与中断节点，详情页据此高亮。
    if result.status == "interrupted":
        run.interrupt_type = "hitl"
        run.interrupt_node_id = (result.visited[-1] if result.visited else "")[:100]
    await session.flush()

    outputs = result.outputs or {}
    handoff = bool(outputs.get("_handoff"))
    return WorkflowExecution(
        run_id=run.id,
        status=status,
        workflow_id=workflow_row.id,
        workflow_version_id=version_id,
        final_reply=str(outputs.get("final_reply") or ""),
        handoff=handoff,
        handoff_reason=str(outputs.get("handoff_reason") or ""),
        error=result.error or "",
    )


async def workflow_display_names(
    session: AsyncSession, workflow_ids: set[int]
) -> dict[int, str]:
    """返回运行表"工作流"列所需的 ``{workflowId: 名称}`` 映射。"""
    ids = {wid for wid in workflow_ids if wid}
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(DashboardResource.id, DashboardResource.name).where(
                DashboardResource.resource == WORKFLOW_RESOURCE,
                DashboardResource.id.in_(ids),
            )
        )
    ).all()
    return {int(wid): name or "" for wid, name in rows}
