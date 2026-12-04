"""工作流节点注册表——单一事实来源（里程碑 M5）。

FlowGram 编辑器（消费 nodeSpecs JSON）与后端执行器共用这一份注册表，
从而根除了 agent-desk 时期的经典 bug：编辑器画得出 loop/http/code 节点，
后端校验器却一概拒绝。

新增一个节点＝新增一条注册项 -> 编辑器和执行器自动同步可见。
这条约束是刻意的：任何"只在一边生效"的旁路定义都是未来的漂移源。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class NodeCategory(str, Enum):
    TRIGGER = "trigger"
    LOGIC = "logic"
    AI = "ai"
    ACTION = "action"
    TERMINAL = "terminal"


class PortType(str, Enum):
    START = "start"
    END = "end"


@dataclass
class PortDef:
    name: str
    type: str = "default"       # 取值：default / condition_true / condition_false
    label: str = ""


@dataclass
class NodeSpec:
    """单个工作流节点类型的定义。"""

    type: str
    label: str
    category: NodeCategory
    description: str
    inputs: list[PortDef] = field(default_factory=lambda: [PortDef("in", PortType.START)])
    outputs: list[PortDef] = field(default_factory=lambda: [PortDef("out", PortType.END)])
    config_schema: dict[str, Any] = field(default_factory=dict)  # 节点配置的 JSON Schema
    # 为 False 表示"仅编辑器可见、不可执行"。编辑器会置灰，执行期也会明确报错，
    # 而不是像旧版那样先静默接受、再在运行时报错。
    executable: bool = True   # False 表示仅编辑器可见；若强行标 True 会重新引入定义漂移
    risk: str = "read_only"   # 取值：read_only / write / hitl


# === 节点定义（单一事实来源） ===
_NODE_SPECS: dict[str, NodeSpec] = {
    "start": NodeSpec(
        type="start", label="Start", category=NodeCategory.TRIGGER,
        description="Workflow entry point. Receives the customer message.",
        inputs=[], outputs=[PortDef("out")],
    ),
    "intent_recognition": NodeSpec(
        type="intent_recognition", label="Intent Recognition", category=NodeCategory.AI,
        description="Classify intent via the two-tier rule+LLM classifier (M4).",
        config_schema={"type": "object", "properties": {"use_llm": {"type": "boolean", "default": True}}},
    ),
    "knowledge_retrieve": NodeSpec(
        type="knowledge_retrieve", label="Knowledge Retrieve", category=NodeCategory.AI,
        description="Retrieve relevant knowledge chunks from the vector store.",
        config_schema={
            "type": "object",
            "properties": {"top_k": {"type": "integer", "default": 8}, "threshold": {"type": "number", "default": 0.3}},
        },
    ),
    "condition": NodeSpec(
        type="condition", label="Condition", category=NodeCategory.LOGIC,
        description="Branch based on a state field (e.g. intent == complaint).",
        outputs=[PortDef("true", "condition_true", "True"), PortDef("false", "condition_false", "False")],
        config_schema={
            "type": "object",
            "properties": {"field": {"type": "string"}, "operator": {"type": "string", "enum": ["eq", "neq", "in"]}, "value": {}},
            "required": ["field", "operator", "value"],
        },
    ),
    "llm_reply": NodeSpec(
        type="llm_reply", label="LLM Reply", category=NodeCategory.AI,
        description="Generate a reply via the LLM gateway with citation validation.",
        config_schema={"type": "object", "properties": {"model": {"type": "string"}, "max_tokens": {"type": "integer"}}},
    ),
    "query_order": NodeSpec(
        type="query_order", label="Query Order", category=NodeCategory.ACTION,
        description="Query order status (built-in tool, tenant-isolated).",
        config_schema={"type": "object", "properties": {"order_id": {"type": "string"}}},
    ),
    "create_ticket": NodeSpec(
        type="create_ticket", label="Create Ticket", category=NodeCategory.ACTION,
        description="Create a support ticket. Requires HITL confirmation.",
        risk="hitl",
        config_schema={"type": "object", "properties": {"title": {"type": "string"}, "priority": {"type": "string"}}},
    ),
    "handoff": NodeSpec(
        type="handoff", label="Handoff to Human", category=NodeCategory.TERMINAL,
        description="Transfer the conversation to a human agent.",
        outputs=[], risk="write",
        config_schema={"type": "object", "properties": {"reason": {"type": "string"}}},
    ),
    "reply": NodeSpec(
        type="reply", label="Send Reply", category=NodeCategory.TERMINAL,
        description="Send the final reply to the customer and end the workflow.",
        outputs=[],
    ),
    # 注意：loop/http/code 是刻意不注册为可执行的。若编辑器确需展示它们，
    # 就标成 executable=False，并在执行期给出明确错误——绝不重演"先接受后拒绝"的旧 bug。
    "code": NodeSpec(
        type="code", label="Code (Sandbox)", category=NodeCategory.LOGIC,
        description="Execute sandboxed code (M6 E2B). Not executable until sandbox wired.",
        executable=False, risk="write",
    ),
}


def get_spec(node_type: str) -> NodeSpec | None:
    return _NODE_SPECS.get(node_type)


def all_specs() -> list[NodeSpec]:
    return list(_NODE_SPECS.values())


def to_flowgram_node_specs() -> list[dict[str, Any]]:
    """生成供 FlowGram 编辑器消费的 nodeSpecs JSON。"""
    return [
        {
            "type": s.type,
            "label": s.label,
            "category": s.category.value,
            "description": s.description,
            "inputs": [{"name": p.name, "type": p.type, "label": p.label} for p in s.inputs],
            "outputs": [{"name": p.name, "type": p.type, "label": p.label} for p in s.outputs],
            "configSchema": s.config_schema,
            "disabled": not s.executable,  # 编辑器据此刻置灰不可执行节点
        }
        for s in _NODE_SPECS.values()
    ]


def validate_node_type(node_type: str) -> None:
    """后端校验复用同一份注册表——结构上杜绝两边定义不一致。"""
    spec = get_spec(node_type)
    if spec is None:
        raise ValueError(f"Unknown node type: {node_type}")
    if not spec.executable:
        raise ValueError(f"Node type '{node_type}' is not executable: {spec.description}")
