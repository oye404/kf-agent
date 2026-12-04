"""坐席档案、客服组与排班。

客服组 ``AgentTeam`` 与排班 ``AgentTeamSchedule`` 服务于自动分配：分配服务按
"组 → 成员 → 当前是否在班"筛选候选坐席，再结合技能与并发上限挑人。

关键区分：``AgentProfile`` 是**人工坐席**，不要与 ``AIAgent`` 混淆——后者是智能体。
早期把后台 ``/agent/*`` 路由映射到 ``t_ai_agent``，导致分配人下拉框把 AI 智能体
也当同事列了出来。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class AgentProfile(Base, AuditMixin):
    """人工客服的坐席档案。

    ``AIAgent`` 是智能体，这里则是真人坐席：属于哪个组、最多同时接待多少会话、
    是否接受自动分配。agent-desk 用 ``t_agent_profile`` 存它；把后台的 ``/agent/*``
    路由映射到 ``t_ai_agent`` 会让分配人下拉框把 AI 智能体也列成同事。
    """

    __tablename__ = "t_agent_profile"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 所属客服组；0 表示未分组。
    team_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    agent_code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    display_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    avatar: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # 头像资源 ID（资源表里的文件），与 ``avatar`` URL 二选一使用。
    avatar_asset_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 服务状态：0=空闲（可选人时优先），非 0=忙碌/离线；默认 1。
    service_status: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 并发达上限后不再参与自动分配，避免一个人被压垮。
    max_concurrent_count: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    # 优先级，数值越大越优先被分配。
    priority_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 是否允许系统自动派单；关闭后只能手动指派。
    auto_assign_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 离线时是否继续接收留言（留言不占并发额度）。
    receive_offline_message: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: 逗号分隔的技能 id/名称，供 ``skill`` 分配策略与会话标签做匹配
    #: （见 ``services/assignment.py``）。
    skill_ids: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    last_online_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 最近一次状态变更时间，用于统计在线时长。
    last_status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AgentTeam(Base, AuditMixin):
    """人工客服组（"客服组"）。

    以前是 ``t_dashboard_resource`` 里的 JSON 文档。团队被
    ``AgentProfile.team_id``、``Conversation.current_team_id`` 与 ``AIAgent.team_ids``
    引用，必须能在 SQL 里 join/筛选——分配服务正是按组、成员、排班来挑候选人的。
    """

    __tablename__ = "t_agent_team"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 组长用户 ID；0 表示未设置。
    leader_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # 0=正常；非 0=停用（停用组不参与分配）。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AgentTeamSchedule(Base, AuditMixin):
    """一个组的一个值班时段。

    时间刻意存**无时区的本地时间**：后台的 ``datetime-local`` 输入本身不带时区，
    运营填"09:00–18:00"指的就是办公室墙上时钟。两边都保持无时区，"这个组现在在
    不在班"就退化成与 ``datetime.now()`` 的纯比较，不必做时区换算。
    """

    __tablename__ = "t_agent_team_schedule"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    team_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 注意：这里不带 timezone，是有意为之（见类文档）。
    start_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # 0=生效；非 0=停用。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
