"""定时任务执行记录（P2-3）。

每次调度运行写一行，供后台的定时任务历史页展示。多副本部署时同一个任务可能被
多个进程同时触发，抢到数据库锁的那个真的执行，其余记为 ``skipped``——因此
"这次没跑"和"这次跑失败了"必须能区分，否则运维会误判。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import Base


class CronJobRun(Base):
    """一次已注册任务的执行记录，即后台看到的定时任务历史。"""

    __tablename__ = "t_cron_job_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_name: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    #: 取值：running / succeeded / failed / skipped（另一个副本持有锁，未执行）
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    # 触发来源：scheduler（定时）/ manual（手动补跑）。
    triggered_by: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduler")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 任务输出的 JSON 摘要（处理条数、关键结果等）。
    output: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
