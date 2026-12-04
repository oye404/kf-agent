"""通用数据结构：统一响应体、分页、租户上下文、错误码。

这几个结构是全项目的对外契约，前端的解析逻辑直接依赖字段名与错误码取值，
改动等于破坏接口兼容性。
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class JsonResult(BaseModel, Generic[T]):
    """统一的接口响应格式，与 agent-desk 在协议层兼容。

    **字段名 ``errorCode`` 属于公开契约，不能改**。原因有两个：
    agent-desk 就是把状态字段序列化成这个名字；前端在收到 3000/3002 时会清理
    本地会话并跳登录页。把它改成 ``code`` 或 ``error_code``，表现是"用户明明登录了
    却一直被踢出去"，而且从后端日志上完全看不出问题。
    """

    success: bool = True
    errorCode: int = 0
    message: str = ""
    data: T | None = None

    @property
    def code(self) -> int:
        """给仍在用 ``code`` 这个叫法的内部调用方留的只读别名。"""
        return self.errorCode


class PageInfo(BaseModel):
    page: int = 1
    limit: int = 20
    total: int = 0


class PageResult(BaseModel, Generic[T]):
    """分页响应：``data.results`` + ``data.page``（前端按此结构取数）。"""

    results: list[T]
    page: PageInfo


class ErrorResponse(BaseModel):
    success: bool = False
    code: int
    message: str
    error_id: str | None = None


class ErrorCode:
    """错误码：六位数字，前三段表示业务域。

    3xxx 段与 agent-desk 的 ``errorsx`` 逐值对齐——前端会对 3000/3002 做特殊处理
    （清本地会话）。因此这些数字本身也是契约，不能为了"看着整齐"而调整。
    """

    # 1xx 段：通用错误
    OK = 0
    INVALID_PARAM = 100001
    UNAUTHORIZED = 100401
    FORBIDDEN = 100403
    NOT_FOUND = 100404
    RATE_LIMITED = 100429
    INTERNAL = 100500

    # 3xxx 段：鉴权（与 agent-desk errorsx 对齐）
    AUTH_UNAUTHORIZED = 3000
    AUTH_FORBIDDEN = 3001
    AUTH_INVALID_TOKEN = 3002
    AUTH_INVALID_ACCOUNT = 3003
    AUTH_CREDENTIAL_LOCKED = 3004

    # 2xx 段：会话与消息
    CONVERSATION_NOT_FOUND = 200404
    MESSAGE_EMPTY = 200001
    CLIENT_MSG_ID_DUPLICATE = 200409

    # 3xx 段：智能体执行
    AI_REPLY_TIMEOUT = 300408
    CIRCUIT_BREAKER_OPEN = 300503
    INTENT_CLASSIFIER_FAILED = 300501
    CITATION_HALLUCINATION = 300502
    HITL_PENDING = 300409

    # 4xx 段：工具调用
    TOOL_NOT_FOUND = 400404
    TOOL_RATE_LIMITED = 400429
    TOOL_POLICY_DENIED = 400403
    TOOL_IDEMPOTENT_REPLAY = 400409

    # 5xx 段：长期记忆
    MEM0_WRITE_FAILED = 500503
    MEM0_SEARCH_TIMEOUT = 500504
