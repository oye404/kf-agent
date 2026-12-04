"""MCP（模型上下文协议）集成包。

对外只暴露远程工具列举与调用两类能力，以及最小化的配置与错误类型。
真正的权限治理不在这里，而由调用方在进入本模块之前完成。
"""

from kf_agent.mcp.client import (
    MCPError,
    MCPServerConfig,
    call_remote_tool,
    list_remote_tools,
)

__all__ = ["MCPError", "MCPServerConfig", "call_remote_tool", "list_remote_tools"]
