"""MCP 远程工具的动态注册。

MCP 工具与内置工具不同：它们来自外部 MCP 服务器，运行时才知道有哪些、参数
长什么样。这个模块负责把智能体配置里的 ``allowed_mcp_tools``（JSON）解析成
``ToolSpec`` 并注册进工具注册表，使 AI 客服能像内置工具一样调用它们。

注册出的 ToolSpec 与内置工具走完全相同的 ``ToolDispatcher`` 分发路径，
因此策略、风险确认、幂等、脱敏、审计这些横切关注点都不会被绕过——
MCP 工具不是"裸调"，而是被平台治理过的正式工具。
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, create_model
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.mcp import MCPServerConfig, call_remote_tool
from kf_agent.models.resource_store import DashboardResource
from kf_agent.tools.registry import (
    RiskLevel,
    ToolSpec,
    has_tool,
    register_spec,
    unregister_specs,
)

# MCP 工具名与内置工具冲突时的前缀，也用于标识"动态注册来源"。
MCP_NAME_PREFIX = "mcp_"


def _json_list(raw: str | None) -> list[dict[str, Any]]:
    """解析 ``allowed_mcp_tools`` 这类 JSON 数组列，异常退化为空列表。"""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


async def _find_server_row(
    session: AsyncSession, server_code: str
) -> tuple[DashboardResource, dict[str, Any]] | None:
    """按 serverCode 定位 MCP 服务器存储行，返回 (行, payload)。"""
    if not server_code:
        return None
    rows = (
        (
            await session.execute(
                select(DashboardResource).where(
                    DashboardResource.resource == "mcp",
                    DashboardResource.status == 0,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        try:
            payload = json.loads(row.payload or "{}")
        except json.JSONDecodeError:
            payload = {}
        code = str(
            payload.get("code") or payload.get("serverCode") or payload.get("name") or ""
        )
        if code == server_code or str(row.id) == server_code:
            return row, payload
    return None


async def _server_tools(
    session: AsyncSession,
    row: DashboardResource,
    payload: dict[str, Any],
    config: MCPServerConfig,
) -> list[dict[str, Any]]:
    """取服务器工具清单：优先用存储里缓存的 ``tools``，缺失时实时拉取并回写。"""
    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        return tools
    from kf_agent.mcp import MCPError, list_remote_tools

    try:
        tools = await list_remote_tools(config)
    except (MCPError, Exception):  # noqa: BLE001 - 拉不到工具则视为无工具
        return []
    payload["tools"] = tools
    row.payload = json.dumps(payload, ensure_ascii=False, default=str)
    await session.flush()
    return tools


_JSON_TYPE_MAP = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def build_args_schema(tool_code: str, input_schema: Any) -> type[BaseModel]:
    """把 MCP 工具的 JSON Schema 动态转成 Pydantic 参数模型。

    嵌套结构一律降级为 ``dict`` / ``list``：MCP 工具的入参绝大多数是平铺的
    标量字段，深层次嵌套交给模型自行填 JSON，再由远程服务端二次校验。
    """
    if not isinstance(input_schema, dict):
        input_schema = {"type": "object", "properties": {}}
    properties = input_schema.get("properties") or {}
    required = set(input_schema.get("required") or [])
    fields: dict[str, Any] = {}
    for key, prop in properties.items():
        if not isinstance(prop, dict) or not isinstance(key, str):
            continue
        py_type = _JSON_TYPE_MAP.get(str(prop.get("type", "string")), str)
        fields[key] = (py_type, ... if key in required else None)
    if not fields:
        # 无 schema 的兜底：接受一个自由文本输入。
        fields["input"] = (str, None)
    # 名称里去掉非标识符字符，避免 create_model 报非法字段名。
    model_name = "MCP_" + "".join(ch if ch.isalnum() else "_" for ch in tool_code)
    return create_model(model_name, **fields)


def _make_handler(config: MCPServerConfig, tool_name: str):
    """构造一个调用远程 MCP 工具的 handler，闭包捕获服务器配置。

    远程工具返回的是 ``{isError, content, text}`` 信封，这里剥掉信封、
    把 ``text`` 尽量解析回结构化数据，让模型拿到干净的结果而不是包装层。
    """

    async def handler(validated: BaseModel, ctx: Any) -> Any:
        result = await call_remote_tool(
            config, tool_name, validated.model_dump(exclude_none=True)
        )
        if result.get("isError"):
            return {"error": result.get("text") or "remote tool failed"}
        text = str(result.get("text") or "")
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return {"result": text}
        return parsed if isinstance(parsed, (dict, list)) else {"result": text}

    return handler


async def register_mcp_tools(
    session: AsyncSession, allowed_mcp_tools: str | None
) -> list[str]:
    """把智能体配置的 MCP 工具注册进工具注册表，返回本次注册的工具名。

    工具名用配置里的 ``toolCode``；与内置工具重名时加 ``mcp_`` 前缀避免覆盖。
    调用方需在轮次结束后用 :func:`unregister_mcp_tools` 清理，防止跨智能体泄漏。
    """
    specs = _json_list(allowed_mcp_tools)
    names: list[str] = []
    for item in specs:
        server_code = str(item.get("serverCode") or "")
        tool_code = str(item.get("toolCode") or item.get("toolName") or "")
        tool_name = str(item.get("toolName") or tool_code)
        if not server_code or not tool_code:
            continue

        located = await _find_server_row(session, server_code)
        if located is None:
            continue
        row, payload = located

        config = MCPServerConfig.parse(payload)
        if not config.configured:
            continue

        tools = await _server_tools(session, row, payload, config)
        input_schema = next(
            (t.get("inputSchema") for t in tools if t.get("name") == tool_name), None
        )

        name = tool_code if not has_tool(tool_code) else f"{MCP_NAME_PREFIX}{tool_code}"
        description = str(
            item.get("description") or item.get("title") or tool_name or tool_code
        )
        is_write = str(item.get("riskLevel") or "").lower() == "write"

        spec = ToolSpec(
            name=name,
            description=description,
            args_schema=build_args_schema(tool_code, input_schema),
            risk_level=RiskLevel.WRITE if is_write else RiskLevel.READ_ONLY,
            requires_confirmation=bool(item.get("requireConfirmation")),
            timeout_ms=30000,
            handler=_make_handler(config, tool_name),
            tags=("mcp",),
        )
        register_spec(spec)
        names.append(name)

    return names


def unregister_mcp_tools(names: list[str]) -> None:
    """清理本轮动态注册的 MCP 工具。"""
    unregister_specs(names)
