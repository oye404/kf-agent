"""通用后台资源表。

agent-desk 有约 20 种后台资源（标签、快捷回复、文档页、社区、技能定义、AI 工作流、
客服组、通知……）各自一张表。Python 重写版保持**接口层完全不变**，但收敛了领域
表结构：尚未迁移到专用表的资源，以 JSON 文档的形式存在 ``t_dashboard_resource`` 里，
只把前端需要筛选的公共列（名称/状态/排序/组织）提成真实字段。

这是真正的持久化实现（列表筛选、分页、乐观更新都走数据库），不是桩。以后把某个
资源迁到专用表，只需替换对应仓库，路由层无需改动。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import Base


class DashboardResource(Base):
    """一种后台资源的一条记录。

    ``resource`` 是资源类型标识（如 tag / quick_reply），与 ``id`` 一起定位一条记录；
    资源之间的引用也以"类型 + id"的形式写在 ``payload`` 里，因此迁移到专用表时
    只需把 payload 的字段摊平。
    """

    __tablename__ = "t_dashboard_resource"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 资源类型标识，同一类型下的记录共享 payload 结构。
    resource: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # 提列出来的名称，供列表展示与搜索。
    name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    # 0=正常；非 0=停用（具体语义由各资源自行解释）。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 资源的完整数据 JSON；结构随 resource 类型而异，不做统一约束。
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    create_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
