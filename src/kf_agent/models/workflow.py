"""工作流运行的审计模型。

agent-desk 把每次工作流执行写入 ``t_ai_workflow_run``，并为途经的每个节点写一条
``t_ai_workflow_node_run``，后台的 ``/ai-workflow-runs`` 页面正好读这两张表。
Python 重写版曾在 ``Message`` / ``AgentRun`` / ``AgentStep`` 上保留 ``workflow_run_id``
列，却没有创建被引用的表，导致该页面完全没有数据源。

运行状态用整数而非字符串，是因为前端按 1/2/3 传筛选值（见
``domain.workflow_status``），写入与投影两侧必须一致，改任何一侧都会让筛选失准。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class AIWorkflowRun(Base, AuditMixin):
    """一次工作流执行。

    ``definition`` 是本次实际执行的定义快照：工作流可能在运行期间被编辑，若回看时
    用"当前定义"渲染流程图，节点数、连线都会对不上历史运行，所以必须把当时那份
    存下来。
    """

    __tablename__ = "t_ai_workflow_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workflow_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, index=True)
    # 具体执行的工作流版本；工作流本身可有多版本。
    workflow_version_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, index=True
    )
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, index=True)
    ai_agent_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, index=True)
    # 触发本次运行的用户消息。
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 1=completed（已完成）, 2=interrupted（被中断）, 3=failed（失败）
    # （取值见 domain.workflow_status）
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 中断类型与中断所在节点；未中断时为空串。
    interrupt_type: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    interrupt_node_id: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: 实际执行的定义快照（后台渲染流程图需要）。
    definition: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.started_at:
            self.started_at = datetime.utcnow()


class AIWorkflowNodeRun(Base):
    """工作流中单个节点的执行记录。

    只存截断后的输入/输出预览：完整报文在链路追踪里，审计页要的是"哪个节点慢、
    哪里报错"，而不是大字段全文。
    """

    __tablename__ = "t_ai_workflow_node_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    workflow_run_id: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, index=True
    )
    # 节点 ID（定义图里的节点标识，不是自增主键）。
    node_id: Mapped[str] = mapped_column(String(100), nullable=False, default="", index=True)
    # 节点类型（llm / condition / tool / handoff 等）。
    node_type: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    # 节点状态，与运行状态同套 1/2/3 编码。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0, index=True)
    input_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.started_at:
            self.started_at = datetime.utcnow()
        if not self.created_at:
            self.created_at = datetime.utcnow()
