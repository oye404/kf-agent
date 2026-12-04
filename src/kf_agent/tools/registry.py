"""工具注册表——工具治理的第一层（对应设计文档 SPEC 10 第 1 节）。

规则很硬：模型能调用的每一个能力，都必须在这里声明静态规格，包括
参数模式（且禁止多余字段）、风险等级、限流配置、结果长度上限。

"注册表是唯一入口"是这个设计的核心价值：没有任何工具能被"裸调"。
分发器只能通过注册表拿到工具，因此权限、限流、审计这些横切关注点
才有可能被统一加在同一个位置。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from kf_agent.middleware.pii import redact_pii


class RiskLevel(str, Enum):
    READ_ONLY = "read_only"      # 只读，可直接执行
    WRITE = "write"              # 有写入副作用，默认需人工确认
    DESTRUCTIVE = "destructive"  # 破坏性操作，必须人工确认


class ToolError(Exception):
    """所有工具异常的基类，向上交给分发器统一处理。"""


class ToolNotFound(ToolError):
    """工具未注册。"""


class ToolValidationError(ToolError):
    """参数不合规。"""


class ToolDenied(ToolError):
    """被策略拒绝。"""


class ToolContext(BaseModel):
    """执行上下文，由运行时注入，**永远不由模型提供**。

    这条边界是安全前提：客户 id、数据库会话这些字段如果来自模型，
    就等于把越权能力交给了模型。模型只能决定"调哪个工具、传什么业务参数"。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    conversation_id: int = 0
    customer_id: int | None = None
    user_id: int = 0
    agent_run_id: int | None = None
    idempotency_key: str | None = None
    #: 本轮允许调用的工具集（组织策略与技能白名单的交集）。
    #: ``None`` 表示不额外限制；``tool_search`` 会用它与检索结果求交，
    #: 保证它推荐出来的工具一定是本轮真能调的，不会出现"能看见但调不动"。
    allowed_tools: list[str] | None = None
    session: Any = None  # 数据库会话，由服务端注入


@dataclass
class ToolSpec:
    """单个工具的静态声明。"""

    name: str
    description: str                      # 会进提示词，直接影响模型选工具的准确率
    args_schema: type[BaseModel]
    risk_level: RiskLevel = RiskLevel.READ_ONLY
    rate_limit: dict[str, int] = field(default_factory=dict)  # 如 {"per_minute": 10}
    result_max_bytes: int = 4096          # 结果截断阈值，防止一次查询把上下文撑爆
    timeout_ms: int = 8000                # 超时上限，防止某个工具拖死整轮对话
    requires_confirmation: bool | None = None   # 显式指定时覆盖风险等级的默认推断
    handler: Callable[..., Any] | None = None
    tags: tuple[str, ...] = ()

    @property
    def confirm_required(self) -> bool:
        """是否需要人工确认。

        默认规则：写操作与破坏性操作都要确认。显式声明优先于默认规则，
        以便为个别"低风险写操作"开白名单。
        """
        if self.requires_confirmation is not None:
            return self.requires_confirmation
        return self.risk_level in (RiskLevel.WRITE, RiskLevel.DESTRUCTIVE)

    def openai_schema(self) -> dict[str, Any]:
        """转成 OpenAI function calling 规范的工具声明。"""
        schema = self.args_schema.model_json_schema()
        schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }

    def as_structured_tool(self) -> Any:
        """把本工具包装成 LangChain ``StructuredTool`` 运行时载体。

        LangChain 的 ``StructuredTool`` 负责 schema 转换与输入校验，本方法
        只做"治理元数据 -> LangChain tool"的桥接，**不改变执行语义**：真正的
        执行路径仍是 ``ToolDispatcher`` 走 ``spec.handler(validated, ctx)``，
        保证风险裁决、限流、幂等、脱敏这些横切关注点不被绕过。

        因此这里用 ``StructuredTool`` 的 ``from_function`` 形式注册一个占位
        函数，仅用于暴露 name/description/args_schema 供 LangGraph 的
        ``ToolNode`` 或 ``bind_tools`` 使用；实际分发仍由本项目自己完成。
        """
        from langchain_core.tools import StructuredTool

        # 治理字段作为 metadata 挂到 LangChain tool 上，供 LangGraph 节点
        # 读取风险等级等元数据（例如未来在 ToolNode 里做确认门控）。
        metadata = {
            "risk_level": self.risk_level.value,
            "requires_confirmation": self.confirm_required,
            "rate_limit": dict(self.rate_limit),
            "result_max_bytes": self.result_max_bytes,
            "timeout_ms": self.timeout_ms,
        }

        def _bridge(**kwargs: Any) -> Any:
            # 占位：参数已被 StructuredTool 校验为合法对象，但实际执行
            # 仍必须经过 ToolDispatcher（策略/限流/幂等/脱敏）。这里抛出的
            # 异常用于兜底提示，正常链路不会走到。
            raise RuntimeError(
                f"Tool '{self.name}' must be dispatched via ToolDispatcher"
            )

        return StructuredTool.from_function(
            func=_bridge,
            name=self.name,
            description=self.description,
            args_schema=self.args_schema,
            metadata=metadata,
        )

    def to_dict(self) -> dict[str, Any]:
        """给后台管理界面看的工具详情。"""
        return {
            "name": self.name,
            "description": self.description,
            "riskLevel": self.risk_level.value,
            "requiresConfirmation": self.confirm_required,
            "rateLimit": self.rate_limit,
            "resultMaxBytes": self.result_max_bytes,
            "timeoutMs": self.timeout_ms,
            "argsSchema": self.args_schema.model_json_schema(),
            "tags": list(self.tags),
        }


_registry: dict[str, ToolSpec] = {}


def tool(
    name: str,
    description: str,
    args_schema: type[BaseModel],
    risk_level: RiskLevel = RiskLevel.READ_ONLY,
    rate_limit: dict[str, int] | None = None,
    result_max_bytes: int = 4096,
    timeout_ms: int = 8000,
    requires_confirmation: bool | None = None,
    tags: tuple[str, ...] = (),
):
    """工具注册装饰器。被装饰函数接收 (校验后的参数, 上下文) 两个入参。"""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        spec = ToolSpec(
            name=name,
            description=description,
            args_schema=args_schema,
            risk_level=risk_level,
            rate_limit=dict(rate_limit or {}),
            result_max_bytes=result_max_bytes,
            timeout_ms=timeout_ms,
            requires_confirmation=requires_confirmation,
            handler=func,
            tags=tags,
        )
        _registry[name] = spec
        return func

    return decorator


def validate_args(spec: ToolSpec, args: dict[str, Any] | str | None) -> BaseModel:
    """按声明的模式校验模型给的参数。

    模型给的参数永远是"不可信输入"：可能是字符串形式的 JSON、可能带多余字段、
    可能类型全错。这里统一做三件事——尝试解析、要求必须是对象、按模式强校验。
    任何一步失败都抛 ToolValidationError，绝不尝试"猜测并修正"模型意图。
    """
    raw: Any = args
    if isinstance(args, str):
        try:
            raw = json.loads(args) if args.strip() else {}
        except json.JSONDecodeError as exc:
            raise ToolValidationError(f"arguments are not valid JSON: {exc}") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ToolValidationError("arguments must be a JSON object")
    try:
        return spec.args_schema.model_validate(raw)
    except ValidationError as exc:
        # 只抛出第一条错误：模型看到完整错误列表反而容易改乱。
        raise ToolValidationError(exc.errors()[0].get("msg", "invalid arguments")) from exc


def get_tool(name: str) -> ToolSpec:
    spec = _registry.get(name)
    if spec is None:
        raise ToolNotFound(name)
    return spec


def has_tool(name: str) -> bool:
    return name in _registry


def list_tools() -> list[ToolSpec]:
    """列出全部工具，按名字排序保证提示词顺序稳定（利于缓存命中）。"""
    return sorted(_registry.values(), key=lambda s: s.name)


def tool_schemas(names: list[str] | None = None) -> list[dict[str, Any]]:
    """生成 OpenAI 格式的工具声明列表，供函数调用使用。"""
    specs = list_tools()
    if names is not None:
        allowed = set(names)
        specs = [s for s in specs if s.name in allowed]
    return [s.openai_schema() for s in specs]


def tool_structured_tools(names: list[str] | None = None) -> list[Any]:
    """把工具集转成 LangChain ``StructuredTool`` 列表，供 LangGraph 使用。

    与 ``tool_schemas``（OpenAI 函数调用声明）不同，这里返回的是可直接
    交给 LangGraph ``ToolNode`` / ``bind_tools`` 的运行时对象。治理字段
    以 metadata 形式保留在每一个 tool 上。
    """
    specs = list_tools()
    if names is not None:
        allowed = set(names)
        specs = [s for s in specs if s.name in allowed]
    return [s.as_structured_tool() for s in specs]


def tool_catalog_text(names: list[str] | None = None) -> str:
    """生成注入系统提示词的工具清单文本（需求 P-2）。

    只列"名字 + 参数名 + 一句话描述"，不贴完整 JSON Schema——
    完整 schema 通过函数调用协议传递，提示词里重复一遍纯属浪费 token。
    """
    specs = list_tools()
    if names is not None:
        allowed = set(names)
        specs = [s for s in specs if s.name in allowed]
    if not specs:
        return "- (no tools available)"
    return "\n".join(
        f"- {s.name}({', '.join(s.args_schema.model_fields)}): {s.description}"
        for s in specs
    )


def sanitize_tool_result(result: Any, max_bytes: int = 4096) -> str:
    """把工具结果序列化、脱敏、截断后再交给模型（需求 P-2 / SPEC 10 第 8 节）。

    顺序不能颠倒：必须先脱敏再截断。反过来做的话，截断点可能正好切在
    手机号中间，脱敏正则就匹配不到了，敏感信息照样会漏出去。
    """
    if isinstance(result, BaseModel):
        text = result.model_dump_json()
    elif isinstance(result, (dict, list)):
        text = json.dumps(result, ensure_ascii=False, default=str)
    else:
        text = str(result)
    text = redact_pii(text)
    encoded = text.encode("utf-8")
    if len(encoded) > max_bytes:
        # 按字节截断后忽略解码错误，避免把多字节汉字切成半个导致解码崩溃。
        text = encoded[:max_bytes].decode("utf-8", errors="ignore") + "...[truncated]"
    return text


def clear_registry() -> None:  # pragma: no cover - 测试辅助
    _registry.clear()


def register_spec(spec: ToolSpec) -> None:
    """动态注册一个工具（用于 MCP 远程工具这类运行时才可知的工具）。"""
    _registry[spec.name] = spec


def unregister_specs(names) -> None:
    """注销一批工具；用于清理上一轮动态注册、本轮已不再需要的工具。"""
    for name in names:
        _registry.pop(name, None)
