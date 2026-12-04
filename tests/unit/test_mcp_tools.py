"""MCP 远程工具动态注册的单元测试。

覆盖：JSON Schema 转 Pydantic、按 serverCode 找服务器、动态注册进工具注册表、
走 ToolDispatcher 完整分发链路执行远程调用、以及轮次结束后的清理。
"""

from __future__ import annotations

import json

from pydantic import BaseModel

from kf_agent.models.resource_store import DashboardResource
from kf_agent.tools.mcp import build_args_schema, register_mcp_tools, unregister_mcp_tools
from kf_agent.tools.registry import has_tool, list_tools


def _server_row(session, payload: dict) -> None:
    session.add(
        DashboardResource(
            resource="mcp",
            name=payload.get("name", ""),
            status=0,
            payload=json.dumps(payload, ensure_ascii=False),
        )
    )


def _allowed(tools: list[dict]) -> str:
    return json.dumps(tools, ensure_ascii=False)


def test_build_args_schema_maps_json_types():
    model = build_args_schema(
        "lookup",
        {
            "type": "object",
            "properties": {
                "orderNo": {"type": "string"},
                "limit": {"type": "integer"},
                "verbose": {"type": "boolean"},
            },
            "required": ["orderNo"],
        },
    )
    assert issubclass(model, BaseModel)
    assert model.model_fields["orderNo"].is_required()
    assert model.model_fields["limit"].default is None
    parsed = model.model_validate({"orderNo": "KF1", "limit": 3, "verbose": True})
    assert parsed.orderNo == "KF1"
    assert parsed.limit == 3
    assert parsed.verbose is True


def test_build_args_schema_empty_falls_back_to_free_text():
    model = build_args_schema("x", None)
    assert "input" in model.model_fields


async def test_register_and_execute_mcp_tool(db_session, monkeypatch):
    _server_row(
        db_session,
        {
            "code": "order-mcp",
            "name": "订单服务",
            "transport": "sse",
            "url": "http://localhost:9999/sse",
            "tools": [
                {
                    "name": "lookup_order",
                    "description": "查询订单",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"orderNo": {"type": "string"}},
                        "required": ["orderNo"],
                    },
                }
            ],
        },
    )
    await db_session.flush()

    captured: dict = {}

    async def fake_call(config, tool_name, arguments):
        captured["tool_name"] = tool_name
        captured["arguments"] = arguments
        return {"isError": False, "content": ["已支付"], "text": "订单已支付"}

    monkeypatch.setattr("kf_agent.tools.mcp.call_remote_tool", fake_call)

    names = await register_mcp_tools(
        db_session,
        _allowed(
            [
                {
                    "toolCode": "lookup_order",
                    "serverCode": "order-mcp",
                    "toolName": "lookup_order",
                    "title": "查订单",
                    "description": "查询订单状态",
                    "riskLevel": "read",
                    "requireConfirmation": False,
                }
            ]
        ),
    )
    assert names == ["lookup_order"]
    assert has_tool("lookup_order")
    assert "lookup_order" in [s.name for s in list_tools()]

    # 走与内置工具相同的分发路径执行。
    from kf_agent.tools import ToolContext, ToolDispatcher

    dispatcher = ToolDispatcher(session=db_session)
    execution = await dispatcher.execute(
        "lookup_order", {"orderNo": "KF2026"}, ToolContext()
    )
    assert execution.ok, execution.error
    assert captured["tool_name"] == "lookup_order"
    assert captured["arguments"] == {"orderNo": "KF2026"}

    # 轮次结束后清理，避免跨智能体泄漏。
    unregister_mcp_tools(names)
    assert not has_tool("lookup_order")


async def test_register_skips_missing_server(db_session):
    names = await register_mcp_tools(
        db_session,
        _allowed([{"toolCode": "x", "serverCode": "no-such", "toolName": "x"}]),
    )
    assert names == []


async def test_conflicting_name_gets_prefix(db_session):
    _server_row(
        db_session,
        {
            "code": "conflict-mcp",
            "transport": "sse",
            "url": "http://localhost:9999/sse",
            "tools": [{"name": "query_order", "inputSchema": {"type": "object"}}],
        },
    )
    await db_session.flush()

    names = await register_mcp_tools(
        db_session,
        _allowed(
            [
                {
                    "toolCode": "query_order",  # 与内置工具重名
                    "serverCode": "conflict-mcp",
                    "toolName": "query_order",
                    "riskLevel": "read",
                }
            ]
        ),
    )
    # 内置工具名被占用，动态工具加前缀避免覆盖。
    assert names == ["mcp_query_order"]
    assert has_tool("query_order")  # 内置工具仍在
    assert has_tool("mcp_query_order")
    unregister_mcp_tools(names)
