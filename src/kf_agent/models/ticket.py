"""工单模型。

工单是 AI 无法闭环时交给人工跟进的结构化凭据。``ticket_no`` 是给客户和坐席看
的单号，全局唯一；``t_ticket_progress`` 是工单的处理流水（每条进展一行），
与工单主体分开是因为进展会持续追加，而列表只读主体。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class Ticket(Base, AuditMixin):
    """工单主体。"""

    __tablename__ = "t_ticket"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 来源：im（会话中创建）/ manual（后台手工建）/ import（导入）
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    # 来源渠道；手工创建的工单为空。
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    customer_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 状态取值：pending（待处理）/ in_progress（处理中）/ done（已完成）。
    # 历史数据里可能残留 processing / resolved / closed，读取时由 API 层做别名归一。
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    current_assignee_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 工单处理完成的时间；未完成时为空。
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TicketProgress(Base):
    """工单的一条处理进展（评论/操作记录），按时间追加。"""

    __tablename__ = "t_ticket_progress"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 进展作者的用户 ID；0 表示系统自动写入。
    author_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
