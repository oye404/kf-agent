"""SSE 事件协议（对应里程碑 M2 / M3）。

定义推给客户端的流式事件类型，以及把它们序列化成 SSE 帧的辅助函数。
前端按 ``type`` 字段分派渲染：打字机效果看 token，工具调用卡片看 tool_call，
"确认/取消"按钮看 hitl_pending。事件类型是前后端之间的契约，改动需同步前端。
"""

from __future__ import annotations

import json
from typing import Any


class SSEEvent:
    """SSE 事件类型常量。"""

    TOKEN = "token"                 # 回复正文的增量片段
    INTENT = "intent"               # 意图识别结果（状态提示）
    EVIDENCE = "evidence"           # 命中的知识依据
    TOOL_CALL = "tool_call"         # 工具调用开始
    TOOL_RESULT = "tool_result"     # 工具调用结果（已脱敏）
    HITL_PENDING = "hitl_pending"   # 等待人工确认写操作
    HANDOFF = "handoff"             # 已转交人工
    FALLBACK = "fallback"           # 走知识库兜底
    ERROR = "error"                 # 可恢复错误 / 熔断
    DONE = "done"                   # 终止事件，携带最终 message_id


def sse_format(event_type: str, payload: dict[str, Any]) -> str:
    """格式化一帧 SSE 数据。

    输出形如 ``data: {"type":"...","..."}\\n\\n``——两个换行是 SSE 协议规定的
    帧分隔符，少了它浏览器不会触发消息事件。
    """
    data = {"type": event_type, **payload}
    # ensure_ascii=False 让中文按 UTF-8 原样输出，避免前端拿到满屏 \\uXXXX。
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def sse_error(code: int, message: str) -> str:
    """格式化错误事件。注意只传可读文案，绝不把原始异常抛给客户端。"""
    return sse_format(SSEEvent.ERROR, {"code": code, "message": message})


def sse_done(message_id: int | None, **extra: Any) -> str:
    """格式化终止事件，允许附加额外字段（如 pending_confirmation）。"""
    return sse_format(SSEEvent.DONE, {"message_id": message_id, **extra})
