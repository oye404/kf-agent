"""客户、会话、消息相关的接口数据结构。

这些模型约束的是接口的输入输出形状。与前端通信时字段用**小驼峰**，
因此内部用下划线命名的字段一律通过 ``alias`` 映射，并开启
``populate_by_name``，让两种写法都能被接受——前端和历史调用方都不必改。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from kf_agent.config import settings

# === 客户 ===
# 会话换取的请求与响应已改为在 ``kf_agent.api.customer`` 里用请求头驱动
# （前端组件不发送请求体，并读取 ``customerSessionToken`` 字段），
# 因此这里不再需要对应的 Pydantic 模型。


# === 会话 ===
class ConversationResponse(BaseModel):
    id: int
    ai_agent_id: int | None
    channel_id: int | None
    customer_id: int | None
    customer_name: str
    status: int
    service_mode: int
    last_message_summary: str
    last_message_at: datetime | None
    ai_reply_rounds: int
    created_at: datetime

    # 允许直接从 ORM 对象构造，省去手写转换层。
    model_config = {"from_attributes": True}


# === 消息 ===
class SendMessageRequest(BaseModel):
    """访客发送消息的请求体，线上格式为小驼峰（见 ``web/lib/api/im.ts``）。"""

    model_config = ConfigDict(populate_by_name=True)

    conversation_id: int = Field(alias="conversationId")
    client_msg_id: str = Field(default="", alias="clientMsgId", max_length=128)
    message_type: str = Field(default="text", alias="messageType", max_length=32)
    # 正文会进入 LLM 上下文；无上限等于把"无限烧 token"的入口敞开。
    content: str = Field(max_length=settings.message_max_length)
    payload: str = Field(default="{}", max_length=settings.message_payload_max_length)


class MessageResponse(BaseModel):
    id: int
    conversation_id: int
    client_msg_id: str
    sender_type: str
    sender_id: int
    message_type: str
    content: str
    payload: str
    send_status: int
    sent_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class ConfirmRequest(BaseModel):
    """人工确认/恢复请求。"""

    model_config = ConfigDict(populate_by_name=True)

    conversation_id: int = Field(alias="conversationId")
    approved: bool
    reason: str | None = None


class MessageFeedbackRequest(BaseModel):
    """客户对一条 AI 回复的赞/踩反馈。

    ``messageId`` 是被评价的回复消息主键；rating 只接受 like/dislike，
    从源头挡住脏值——它会被翻译成 Langfuse 上的 0/1 数值分数。
    """

    model_config = ConfigDict(populate_by_name=True)

    conversation_id: int = Field(alias="conversationId")
    message_id: int = Field(gt=0, alias="messageId")
    rating: Literal["like", "dislike"]
    comment: str | None = Field(default=None, max_length=1000)


# === 健康检查 ===
class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "0.1.0"
