"""可靠异步投递的发件箱记录（里程碑 M6）。

"发件箱模式"解决的是"业务已落库、消息却没发出去"的一致性问题：把待投递任务与业务
变更写在同一事务里，再由后台工作进程轮询投递。进程崩溃或下游超时都不会丢任务，
重试由 ``attempts`` / ``max_attempts`` 控制，超过上限转入死信（``status=3``），
留给人工排查而不是无限重试。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import Base


class OutboxRecord(Base):
    """一条待投递任务。``task_id`` 唯一，天然防止重复入队。"""

    __tablename__ = "t_outbox_record"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 业务侧生成的任务 ID，唯一约束保证同一任务不会重复入队。
    task_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # 任务类型，决定由哪个投递器处理（如 send_message / webhook）。
    task_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 关联的业务对象 ID（如消息 ID），便于按对象排查投递轨迹。
    aggregate_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # 0=待投递 1=重试中 2=已完成 3=死信
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 达到该次数后不再重试，转死信。
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 最早可投递时间：故障后按退避策略推迟重试，工作进程只看已到期的记录。
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
