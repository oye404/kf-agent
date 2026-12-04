"""会话及其参与者、已读状态、标签、事件日志与中断检查点。

核心是 ``Conversation``：它同时承载"路由到哪个智能体/渠道/客户"和"当前由谁接待"，
是转人工、分配、已读、关闭等所有操作的中心。其余表都是围绕它的附属记录：

* ``ConversationParticipant`` 会话参与者（客户、坐席，便于多坐席协作）；
* ``ConversationReadState`` 每个读者的最后已读位置，用于未读数计算；
* ``ConversationTag`` 会话标签的多对多关系，可被分配策略当作技能匹配依据；
* ``ConversationEventLog`` 会话内发生的业务事件流水（转接、关闭、备注等）；
* ``ConversationInterrupt`` 人工确认（HITL）挂起时的检查点，恢复执行所必需。

会话的未读数刻意冗余在 ``Conversation.customer_unread_count`` /
``agent_unread_count`` 上：列表页按未读数排序，每次实时聚合会拖垮查询，代价是
写消息时必须同步递增这两个计数。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class Conversation(Base, AuditMixin):
    """一段客户会话的当前状态快照。

    状态与归属的联动关系：
    AI 接待（1）期间由智能体应答；一旦转人工，写入 ``handoff_at`` 并切到待接入（2），
    坐席接单后进入处理中（3）；关闭（4）后 AI 与坐席都不再应答。
    ``current_assignee_id`` / ``current_team_id`` 是"所有权"标记，只要坐席 ID 非空，
    AI 的作答资格判定就会拒绝本会话。
    """

    __tablename__ = "t_conversation"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ai_agent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    customer_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    # 冗余客户名，避免列表页为每行回查客户表；客户改名时需同步刷新。
    customer_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # 1=AI接待中, 2=待接入, 3=处理中, 4=已关闭（取值见 domain.conversation_status）
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 服务模式：1=人工接待，2=人工服务（AI 不再作答），3=AI 接待。
    service_mode: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    # 排队优先级，数值越大越靠前。
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 当前负责的坐席；非空即表示会话所有权已转给人工。
    current_assignee_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 当前负责的客服组，分配策略按组筛选候选人。
    current_team_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 冗余最后一条消息的 id/时间/摘要，供会话列表排序与预览，无需联表。
    last_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_message_summary: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # 未读数冗余：客户未读（坐席视角）与坐席未读（客户视角）分别维护。
    customer_unread_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    agent_unread_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 首次转人工的时间与原因；一旦写入，AI 不再插手该会话。
    handoff_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    handoff_reason: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    # AI 已回复的轮数，用于成本/效果统计与轮数上限判断。
    ai_reply_rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    close_reason: Mapped[str] = mapped_column(String(256), nullable=False, default="")


class ConversationParticipant(Base, AuditMixin):
    """会话参与人。一个会话可有多个坐席（协办、转接记录），客户通常只有一条。"""

    __tablename__ = "t_conversation_participant"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 参与者类型：customer / agent。
    participant_type: Mapped[str] = mapped_column(String(32), nullable=False)
    participant_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 外部系统里的参与者标识（如企业微信 external_userid），便于回调对齐。
    external_participant_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 0=在会话中；非 0=已离开。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ConversationReadState(Base, AuditMixin):
    """单个读者在某会话中的已读游标，未读数由"最后消息 - 已读位置"推导。"""

    __tablename__ = "t_conversation_read_state"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 读者类型：customer / agent。
    reader_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reader_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 外部读者标识，未登录访客没有内部 ID 时用它定位。
    external_reader_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    last_read_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConversationTag(Base):
    """一条会话标签关系。

    此前标签存在资源表的 JSON 字段里，既无法建索引也无法按标签筛选。本表只负责
    关联，与前端返回的 ``tagIds`` 形状保持一致；标签本身（``t_tag``）仍由资源表承载。
    唯一约束保证同一会话不会重复打同一个标签。
    """

    __tablename__ = "t_conversation_tag"
    __table_args__ = (
        UniqueConstraint("conversation_id", "tag_id", name="uq_conversation_tag"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    tag_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class ConversationEventLog(Base):
    """会话内业务事件流水（转接、关闭、备注、满意度等），面向排查与审计。

    与消息表分开：事件不是客户可见的内容，且量级与读写模式不同（只追加、按会话
    时间线读取），混进消息表会污染未读数与摘要逻辑。
    """

    __tablename__ = "t_conversation_event_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 同一次请求内产生的多条事件共享该 ID，便于串联链路。
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 事件类型（transfer/close/tag/remark 等），由写入方约定。
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # 操作者类型：customer / agent / ai / system。
    operator_type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    operator_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 事件附加上下文 JSON。
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=__import__("sqlalchemy").func.now(), nullable=False
    )


class ConversationInterrupt(Base):
    """人工确认（HITL）挂起时的检查点。

    写类工具被挂起后，整轮执行的现场存进 ``check_point_data``，等员工在后台点
    "确认/驳回"再从这里恢复。``check_point_id`` 唯一，保证同一检查点只能被恢复
    一次；``resume_count`` 记录恢复次数，防止反复重放同一确认。``expires_at``
    过后检查点视为过期，需重新发起请求。
    """

    __tablename__ = "t_conversation_interrupt"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    ai_agent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 挂起时所属的运行/步骤/消息/工作流位置，恢复时据此接回原执行现场。
    agent_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    agent_step_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_resume_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    workflow_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    workflow_node_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # 检查点唯一标识；重复提交同一检查点会被数据库拒绝，天然去重。
    check_point_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    # 执行引擎返回的中断 ID 与中断类型（如 tool_confirm）。
    interrupt_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    interrupt_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 0=待确认，1=已恢复，2=已拒绝，3=已过期。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 展示给员工看的确认文案。
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 待确认请求的数据 JSON（工具名、参数、风险说明）。
    request_data: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 恢复执行所需的完整现场快照。
    check_point_data: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    resume_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=__import__("sqlalchemy").func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=__import__("sqlalchemy").func.now(),
        onupdate=__import__("sqlalchemy").func.now(), nullable=False
    )
