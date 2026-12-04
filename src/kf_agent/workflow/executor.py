"""工作流有向无环图（DAG）执行器（里程碑 M5）。

输入一份工作流定义（节点＋边），按注册表里登记的节点处理器逐节点推进，
支持条件分支。执行前会用注册表把每个节点类型校验一遍——注册表是唯一
事实来源，从而杜绝"编辑器画得出来、后端跑不起来"。

失败模式：任一节点处理器抛异常，整轮立即以 ``failed`` 收尾并把已完成
节点与上下文原样带出；定义不合法则连执行都不开始，直接返回 ``invalid``。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from kf_agent.workflow.registry import get_spec, validate_node_type

# 节点处理器契约：接收（节点配置, 共享上下文），返回要合并进上下文的增量。
NodeHandler = Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]
# 逐节点的审计回调。调用方传入后即可把节点执行痕迹落库，供运行详情页渲染。
NodeTraceHook = Callable[[dict[str, Any]], None]

#: 节点审计的预览是数据库列而非二进制大对象，截断到 500 字以保持表格可读。
_PREVIEW_LIMIT = 500


def _preview(value: Any) -> str:
    import json

    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return text[:_PREVIEW_LIMIT]


@dataclass
class WorkflowDef:
    """工作流定义：节点与边。"""

    id: str
    nodes: list[dict[str, Any]]  # [{id, type, config}]
    edges: list[dict[str, str]]  # [{source, target, port?}]
    name: str = ""


@dataclass
class WorkflowResult:
    status: str  # completed / failed / invalid
    outputs: dict[str, Any] = field(default_factory=dict)
    visited: list[str] = field(default_factory=list)
    error: str = ""


class WorkflowExecutor:
    def __init__(self, handlers: dict[str, NodeHandler] | None = None) -> None:
        self.handlers: dict[str, NodeHandler] = handlers or {}

    def register(self, node_type: str, handler: NodeHandler) -> None:
        self.handlers[node_type] = handler

    def validate(self, wf: WorkflowDef) -> list[str]:
        """按注册表校验所有节点类型，返回错误清单（空清单表示通过）。

        校验是"全量收集"而非"遇错即停"：把一份定义里所有问题一次暴露给
        使用者，比只报第一个错更省往返。这里只做结构性检查（类型、边端点、
        唯一入口），不做业务语义校验。
        """
        errors: list[str] = []
        # 先建节点 id 集合，用于校验边的两端是否指向真实存在的节点。
        node_ids = {n["id"] for n in wf.nodes}
        for node in wf.nodes:
            # 两步分开：先确认类型在注册表内，再确认执行器当前持有对应处理器。
            # 后者缺失可能是构造执行器时漏注册，属于部署问题而非定义问题。
            try:
                validate_node_type(node["type"])
            except ValueError as e:
                errors.append(f"node {node['id']}: {e}")
            if node["type"] not in self.handlers:
                errors.append(f"node {node['id']}: no handler for type '{node['type']}'")
        for edge in wf.edges:
            if edge["source"] not in node_ids:
                errors.append(f"edge source not found: {edge['source']}")
            if edge["target"] not in node_ids:
                errors.append(f"edge target not found: {edge['target']}")
        # 入口必须唯一：多个 start 会让"从哪开始"变得不确定。
        starts = [n for n in wf.nodes if n["type"] == "start"]
        if len(starts) != 1:
            errors.append("workflow must have exactly one 'start' node")
        return errors

    async def run(
        self,
        wf: WorkflowDef,
        initial_context: dict[str, Any] | None = None,
        trace: NodeTraceHook | None = None,
    ) -> WorkflowResult:
        """从 start 节点出发、沿边执行整张 DAG。

        ``trace`` 会为每个访问过的节点收到一条字典（``nodeId`` / ``nodeType`` /
        ``status`` / 预览 / ``durationMs``），调用方据此落节点审计行，供看板的
        运行图渲染。它是可选的：M5 时期的测试在没有数据库的情况下直接驱动执行器。
        """
        import time

        errors = self.validate(wf)
        if errors:
            return WorkflowResult(status="invalid", error="; ".join(errors))

        context = dict(initial_context or {})
        nodes_by_id = {n["id"]: n for n in wf.nodes}
        start = next(n for n in wf.nodes if n["type"] == "start")
        current_id: str | None = start["id"]
        visited: list[str] = []
        # 步数上限按节点数放大三倍：正常单链绝不会触顶，但环会很快撞墙，
        # 从而把"意外的死循环"变成一次明确的 failed，而不是把进程拖死。
        max_nodes = len(wf.nodes) * 3

        while current_id and len(visited) < max_nodes:
            node = nodes_by_id[current_id]
            visited.append(node["id"])
            handler = self.handlers[node["type"]]
            started = time.perf_counter()
            try:
                result = await handler(node.get("config", {}), context)
                # 处理器只返回增量，由执行器合并，保证节点之间通过同一份上下文传递数据。
                context.update(result)
            except Exception as e:
                # 失败也要留痕：补齐一条 failed 的 trace 再退出，方便定位是哪个节点炸的。
                if trace is not None:
                    trace(
                        {
                            "nodeId": node["id"],
                            "nodeType": node["type"],
                            "status": "failed",
                            "inputPreview": _preview(node.get("config", {})),
                            "outputPreview": "",
                            "errorMessage": str(e),
                            "durationMs": int((time.perf_counter() - started) * 1000),
                        }
                    )
                return WorkflowResult(status="failed", outputs=context,
                                      visited=visited, error=str(e))
            if trace is not None:
                trace(
                    {
                        "nodeId": node["id"],
                        "nodeType": node["type"],
                        "status": "completed",
                        "inputPreview": _preview(node.get("config", {})),
                        "outputPreview": _preview(result),
                        "errorMessage": "",
                        "durationMs": int((time.perf_counter() - started) * 1000),
                    }
                )

            # 决定下一个节点（条件节点会读取本轮写入的分支端口）。
            next_id = self._next_node(current_id, node, wf.edges, context)
            current_id = next_id

        if len(visited) >= max_nodes:
            # 触顶几乎只可能是环导致的，错误信息里点明"cycle?"提示排查方向。
            return WorkflowResult(status="failed", outputs=context, visited=visited,
                                  error="max node executions exceeded (cycle?)")
        return WorkflowResult(status="completed", outputs=context, visited=visited)

    def _next_node(
        self, current_id: str, node: dict, edges: list[dict], context: dict
    ) -> str | None:
        """解析下一个节点，条件节点按其端口选取分支。"""
        outgoing = [e for e in edges if e["source"] == current_id]
        if not outgoing:
            return None

        node_type = node["type"]
        if node_type == "condition":
            # 分支端口由条件处理器写入上下文（true/false）；缺省按 false 处理，
            # 因为"条件未被满足"是更安全的默认，避免误走真分支触发写操作。
            port = context.get("_condition_port", "false")
            for edge in outgoing:
                if edge.get("port") == port:
                    return edge["target"]
            # 声明的分支找不到时，退到 false 分支兜底。
            for edge in outgoing:
                if edge.get("port") == "false":
                    return edge["target"]
            # 连 false 都没有（定义不完整）时，取第一条出边，至少让流程继续。
            return outgoing[0]["target"]

        # 终态节点按规格本无出边；即便误连了出边，也不应继续往下走。
        spec = get_spec(node_type)
        if spec and not spec.outputs:
            return None
        return outgoing[0]["target"]


# === 内置节点处理器 ===
# 处理器刻意保持"薄"：只做该节点该做的事，真正的回复仍由 AgentGraph 负责。
# 这样运行图有完整审计痕迹，又不会把两套回复逻辑分裂成两个真相。
async def h_start(config: dict, ctx: dict) -> dict:
    return {"_started": True}


async def h_intent(config: dict, ctx: dict) -> dict:
    from kf_agent.intent import IntentClassifier
    classifier = IntentClassifier()
    result = await classifier.classify(ctx.get("user_message", ""))
    return {"intent": result.intent, "intent_confidence": result.confidence}


async def h_condition(config: dict, ctx: dict) -> dict:
    """求值条件表达式，并把结果写入 ``_condition_port`` 供路由使用。"""
    field_name = config.get("field", "")
    op = config.get("operator", "eq")
    expected = config.get("value")
    actual = ctx.get(field_name)
    # 只支持三种运算符；未知运算符一律判为不匹配，宁可不进真分支。
    if op == "eq":
        matched = actual == expected
    elif op == "neq":
        matched = actual != expected
    elif op == "in":
        matched = actual in (expected or [])
    else:
        matched = False
    return {"_condition_port": "true" if matched else "false", "_condition_result": matched}


async def h_knowledge(config: dict, ctx: dict) -> dict:
    # 真正的 RAG 检索在 M6 接入真实向量库，这里先透传已有证据做占位。
    return {"evidence": ctx.get("evidence", [])}


async def h_llm_reply(config: dict, ctx: dict) -> dict:
    from kf_agent.llm import gateway
    messages = [
        {"role": "system", "content": "You are a helpful support assistant."},
        {"role": "user", "content": ctx.get("user_message", "")},
    ]
    # 未配置模型密钥时给确定性占位回复，保证本地与 CI 不依赖外部服务也能跑通。
    if gateway.is_configured():
        resp = await gateway.acomplete(messages)
        return {"reply_text": resp.content}
    return {"reply_text": f"[mock reply] {ctx.get('user_message', '')[:50]}"}


async def h_reply(config: dict, ctx: dict) -> dict:
    return {"_replied": True, "final_reply": ctx.get("reply_text", "")}


async def h_handoff(config: dict, ctx: dict) -> dict:
    return {"_handoff": True, "handoff_reason": config.get("reason", ctx.get("intent", "workflow"))}


async def h_query_order(config: dict, ctx: dict) -> dict:
    # 真实工具在 M10 接入；这里返回桩数据，仅为让运行图连通。
    return {"order": {"id": config.get("order_id", ""), "status": "stub"}}


async def h_create_ticket(config: dict, ctx: dict) -> dict:
    # 建单需要人工确认（需求 P-14），真实实现见 M10；此处只标记待确认。
    return {"ticket": {"title": config.get("title", ""), "status": "pending_hitl"}}


DEFAULT_HANDLERS: dict[str, NodeHandler] = {
    "start": h_start,
    "intent_recognition": h_intent,
    "condition": h_condition,
    "knowledge_retrieve": h_knowledge,
    "llm_reply": h_llm_reply,
    "reply": h_reply,
    "handoff": h_handoff,
    "query_order": h_query_order,
    "create_ticket": h_create_ticket,
}


def create_default_executor() -> WorkflowExecutor:
    ex = WorkflowExecutor(DEFAULT_HANDLERS)
    return ex
