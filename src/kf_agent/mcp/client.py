"""看板 MCP 接口所用最小 MCP 客户端（stdio / SSE）。

外部工具绝不"裸调"：``call_remote_tool`` 是唯一入口，且调用方
（``/api/dashboard/mcp/call_tool``）会先跑完治理检查再进到这里。

连接按调用临时建立而非复用连接池：这里接入的 MCP 服务都是管理员手工配置、
调用频率很低，长连接池带来的收益有限，却会额外引入"连接假死/泄漏"等失败模式，
因此在当前场景下按次连接更稳妥。

失败模式：配置缺失、依赖未安装、超时都统一抛 ``MCPError``，交由上层转成
可读的接口错误，而不是把底层异常原样泄露给前端。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any


class MCPError(Exception):
    pass


@dataclass
class MCPServerConfig:
    name: str = ""
    transport: str = "stdio"  # 取值：stdio / sse / http
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, payload: dict[str, Any]) -> MCPServerConfig:
        # 兼容前端两种写法：transport 或 type；未指定时默认 stdio。
        transport = str(
            payload.get("transport") or payload.get("type") or "stdio"
        ).lower()
        # args / env 可能以 JSON 字符串形式传入（表单序列化），需先尽力解析：
        # 先按 JSON 解析，失败再降级为空格切分（args）或空字典（env）。
        args = payload.get("args") or []
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = args.split()
        env = payload.get("env") or {}
        if isinstance(env, str):
            try:
                env = json.loads(env)
            except json.JSONDecodeError:
                env = {}
        return cls(
            name=str(payload.get("name", "")),
            transport=transport,
            command=str(payload.get("command", "")),
            args=[str(a) for a in args],
            env={str(k): str(v) for k, v in dict(env).items()},
            url=str(payload.get("url") or payload.get("endpoint") or ""),
            headers=dict(payload.get("headers") or {}),
        )

    @property
    def configured(self) -> bool:
        # 本地进程型要看命令，远程型要看 URL——缺任何一项都无法建立连接。
        if self.transport == "stdio":
            return bool(self.command)
        return bool(self.url)


async def _open(config: MCPServerConfig, stack: AsyncExitStack):
    """建立 MCP 会话，返回 session。资源托管在传入的退出栈上，由调用方统一释放。"""
    try:
        from mcp import ClientSession
    except ImportError as exc:  # pragma: no cover - mcp 是已声明的依赖，正常不会缺失
        raise MCPError("mcp package is not installed") from exc

    if config.transport == "stdio":
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        if not config.command:
            raise MCPError("stdio transport requires a command")
        params = StdioServerParameters(
            command=config.command, args=config.args, env=config.env or None
        )
        read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
    else:
        from mcp.client.sse import sse_client

        if not config.url:
            raise MCPError("sse transport requires a url")
        read_stream, write_stream = await stack.enter_async_context(
            sse_client(config.url, headers=config.headers or None)
        )

    session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
    # 必须显式 initialize，否则后续 list/call 会被服务端拒绝。
    await session.initialize()
    return session


async def list_remote_tools(config: MCPServerConfig, timeout_s: float = 15.0) -> list[dict]:
    """列出某个 MCP 服务暴露的工具。"""
    if not config.configured:
        raise MCPError("server is not configured (missing command or url)")

    async def _run() -> list[dict]:
        async with AsyncExitStack() as stack:
            session = await _open(config, stack)
            result = await session.list_tools()
            tools = []
            for tool in result.tools:
                # 用 getattr 逐层兜底读取 annotations.readOnlyHint：
                # 不同版本的 MCP SDK 对注解的支持程度不一致，缺失时应视为"非只读"（更保守）。
                tools.append(
                    {
                        "name": tool.name,
                        "description": tool.description or "",
                        "inputSchema": tool.inputSchema,
                        "readOnly": bool(getattr(tool, "annotations", None)
                                          and getattr(tool.annotations, "readOnlyHint", False)),
                    }
                )
            return tools

    try:
        # 超时兜底：SSE/stdio 握手卡住时不能让看板请求一直挂着。
        return await asyncio.wait_for(_run(), timeout=timeout_s)
    except TimeoutError as exc:
        raise MCPError(f"timed out after {timeout_s}s") from exc


async def call_remote_tool(
    config: MCPServerConfig,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    timeout_s: float = 30.0,
) -> dict:
    """调用 MCP 服务上的工具，并把结果规整成统一结构。"""
    if not config.configured:
        raise MCPError("server is not configured (missing command or url)")

    async def _run() -> dict:
        async with AsyncExitStack() as stack:
            session = await _open(config, stack)
            result = await session.call_tool(tool_name, arguments or {})
            content = []
            # 结果内容可能是文本项，也可能是其它类型；非文本项统一转成字符串，
            # 保证返回值永远是"可序列化的字符串列表"，前端无需再做类型分支。
            for item in getattr(result, "content", []) or []:
                text = getattr(item, "text", None)
                content.append(text if text is not None else str(item))
            return {
                "isError": bool(getattr(result, "isError", False)),
                "content": content,
                "text": "\n".join(c for c in content if c),
            }

    try:
        return await asyncio.wait_for(_run(), timeout=timeout_s)
    except TimeoutError as exc:
        raise MCPError(f"timed out after {timeout_s}s") from exc
