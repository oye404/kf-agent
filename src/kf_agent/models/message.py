"""消息模型。

消息是会话的时间线，也是幂等写入的入口：``(conversation_id, client_msg_id)``
唯一约束保证客户端重试、网络重发都不会产生重复消息——这是全链路去重的基础，
缺了它，网络抖动一次就会让客户看到两条同样的回复。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class Message(Base, AuditMixin):
    """一条消息（客户、坐席、AI 或系统通知）。

    发送状态按时间戳逐步推进：``sent_at`` → ``delivered_at`` → ``read_at``，
    每一列为空即表示尚未到达该阶段，无需额外的状态机字段；``send_status`` 只是
    一个粗粒度的"是否已发出"标记。
    """

    __tablename__ = "t_message"
    __table_args__ = (
        UniqueConstraint("conversation_id", "client_msg_id", name="uk_conversation_client_msg"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 客户端生成的幂等 ID；重试时保持不变，靠唯一约束去重。
    client_msg_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # 服务端请求 ID，用于串联链路日志；与幂等无关。
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 由工作流节点产生的消息会带上运行 ID。
    workflow_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 发送方类型：customer / agent / ai / system
    sender_type: Mapped[str] = mapped_column(String(16), nullable=False)
    sender_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 接收方类型与 ID；群发或系统消息可能为空（0）。
    receiver_type: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    receiver_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 消息类型：text / html / image / attachment
    message_type: Mapped[str] = mapped_column(String(32), nullable=False, default="text")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 附件、引用、卡片等结构化附加信息 JSON。
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 发送状态：0=待发送（默认），1=已发送。
    send_status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 撤回时间；非空即表示消息已撤回，展示层据此替换占位文案。
    recalled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quoted_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
