"""遗留数据迁移的断点状态（P2-5）。

每张被迁移的表一行记录。``last_key`` 是最后一条已提交的源表主键，因此中断后重跑
从 ``WHERE id > last_key`` 继续，而不是把整张表重放一遍。计数器跨多次运行累加；
数据本身按主键 upsert，所以重放一批是无害的（幂等）。

与迁移引擎的分工：本表只存"进度与统计"，不参与数据正确性判定；真正的完整性校验
由 ``--verify`` 扫描源表主键完成，不信任这里的计数。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import Base


class DataMigrationState(Base):
    """单张表的迁移进度与累计统计。``table_name`` 直接作主键，一表一行。"""

    __tablename__ = "t_data_migration_state"

    table_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_table: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 已提交的最后一条源主键；为空表示尚未开始（或刚被 --reset 清空）。
    last_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 以下计数器跨运行累加，仅用于展示，不作为幂等依据。
    processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # PG 的自增序列是否已校正（显式插入主键不会推进序列，需手动 setval）。
    sequence_fixed: Mapped[bool] = mapped_column(nullable=False, default=False)
    # 取值：pending / running / succeeded / partial（结束但有失败行）。
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
