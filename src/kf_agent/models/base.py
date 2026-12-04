"""SQLAlchemy 声明式基类与公共列 Mixin。

两个 Mixin 是表的公共"骨架"，按需组合：

* ``TimestampMixin``：创建/更新时间，时间戳由数据库生成，避免应用服务器时钟漂移；
* ``AuditMixin``：在时间戳之上再加操作人 ID，满足后台的审计要求。

表名统一使用 ``t_`` 前缀（在各模型里通过 ``__tablename__`` 声明），便于与遗留系统
共存时一眼区分新旧表。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有模型的声明式基类；表名前缀 ``t_`` 由各模型自行声明。"""

    pass


class TimestampMixin:
    """创建时间与最后更新时间。

    两者都由数据库的 ``now()`` 生成：``updated_at`` 配了 ``onupdate``，任何 UPDATE
    都会自动刷新，业务代码无需手动维护。
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AuditMixin(TimestampMixin):
    """审计字段，对齐 agent-desk 的 AuditFields（简化版）。

    原系统存了 CreateUserID/CreateUserName/UpdateUserID/UpdateUserName 四列；
    这里只保留用户 ID，用户名在查询时通过关联实时解析，避免改名后历史记录里
    还挂着旧名字。
    """

    create_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    update_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
