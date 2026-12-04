"""AI 智能体配置、版本、运行、步骤、工具调用与模型接入配置。

这几张表构成"智能体从配置到一次执行"的完整链路：

    t_ai_config     模型接入点（对话/向量/重排模型、限流、超时）
        ↑ ai_config_id
    t_ai_agent      智能体主体（提示词、步数上限、灰度比例、绑定的团队/技能/知识库）
        ↑ agent_id
    t_agent_revision 发布快照。线上运行只认已发布版本，编辑中的草稿不生效
        ↓ agent_revision_id
    t_agent_run     一次会话轮次（一轮用户消息触发的一次执行）
        ↓ agent_run_id
    t_agent_step    执行中的每个节点（模型调用、工具、校验……）
        ↓ agent_step_id
    t_agent_tool_call 具体的工具调用记录，含风险等级与幂等键

关键语义：

* 运行记录刻意冗余了 ``prompt_tokens``/``completion_tokens``/``cost_usd``，是为了
  成本报表能直接聚合，不必回放每一步的用量；它们与步级明细同源，不要分别写入。
* ``status`` 等状态列以短字符串存放（见各字段注释），便于人工排查时直接读懂，
  不依赖枚举表。
* 大量 ``*_ids`` / ``*_policy`` 字段是 JSON 或逗号分隔文本而非关联表：这些配置
  按整份读取和覆盖，拆表带来的写放大不划算；需要按其中某个 id 反查时（例如
  "哪些智能体用了技能 12"）改由专门的关联表承担。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class AIConfig(Base, AuditMixin):
    """模型接入配置：一个可被多个智能体复用的模型端点。

    ``model_type`` 决定这份配置用于哪类调用（对话/向量/重排），同一 provider
    下三类模型往往分开配置、各自限流，因此不能合并成一条。
    """

    __tablename__ = "t_ai_config"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="openai")
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    api_key: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    # 取值：llm（对话）/ embedding（向量）/ rerank（重排）
    model_type: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 向量维度仅对 embedding 有意义；其余类型保持 0。
    dimension: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_context_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=30000)
    max_retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    # 每分钟请求数 / 每分钟 token 数配额；0 表示不限制。
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 0=启用，非 0=停用（本项目状态列统一沿用 0=正常的约定）。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")


class AIAgent(Base, AuditMixin):
    """智能体主体配置。

    运行时读取的是 ``published_revision_id`` 指向的快照，而不是这张表本身；
    这里的字段是"当前编辑态"，保存后需发布才会影响线上。
    """

    __tablename__ = "t_ai_agent"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 0=启用；非 0 时 ``can_reply`` 会直接拒绝由该智能体作答。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ai_config_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # ReAct 循环的步数上限，防止工具调用陷入死循环。
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 工具策略 JSON：哪些工具可用、写操作是否需要人工确认、成本上限等。
    tool_policy: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 知识库检索策略 JSON：top_k、分数阈值、重排开关等。
    knowledge_policy: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 服务模式：1=人工接待，2=人机协同（当前实现下会阻断 AI 作答），3=AI 接待。
    service_mode: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    welcome_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 单轮回复的超时秒数；超时按失败处理并走兜底话术。
    reply_timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=180)
    # 灰度比例 0-100。与渠道侧比例取较小值，再按"渠道+会话+智能体"哈希分桶，
    # 保证同一会话在整个生命周期内稳定地落在灰度内或灰度外。
    rollout_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 上一次的灰度值，供"回滚灰度"使用；调整比例时两者互换。
    previous_rollout_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 逗号分隔的团队 ID：该智能体可服务的客服组范围。
    team_ids: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # 转人工策略标识（字符串以兼容旧数据的整数形态）。
    handoff_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    # 兜底策略标识：证据不足或校验失败时如何回应。
    fallback_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    fallback_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 逗号分隔的知识库 ID。
    knowledge_ids: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # 逗号分隔的技能 ID，指向 ``t_skill_definition``。
    skill_ids: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # JSON 数组：允许调用的 MCP 工具白名单。
    allowed_mcp_tools: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # JSON 数组：工作流绑定关系（触发条件 -> workflow_id）。
    workflow_bindings: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # 当前线上生效的版本 ID；为空表示尚未发布，只能预览不能服务客户。
    published_revision_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class SkillDefinition(Base, AuditMixin):
    """可复用的技能：一段追加提示词 + 一份工具白名单。

    最初技能只是 ``t_dashboard_resource`` 里的一个 JSON 文档，导致"哪些智能体用了
    技能 12""这个技能解锁了哪些工具"只能遍历所有智能体、解析所有大字段才能回答。
    而 ``AIAgent.skill_ids`` 本来就按 id 引用技能，编辑器需要一个真正的表来做关联查询。
    """

    __tablename__ = "t_skill_definition"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: 技能被绑定后，追加到智能体系统提示词末尾的指令片段。
    instruction: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: JSON 字符串数组（以 Text 存，读取时反序列化）。
    examples: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    tool_whitelist: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    #: JSON 数组，元素形如 ``{version, snapshot, ...}``，用于"恢复历史版本"。
    versions: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AgentRevision(Base, AuditMixin):
    """智能体的不可变发布快照。

    编辑态改的是 ``t_ai_agent``，发布时把整份定义序列化进 ``definition`` 并记下
    ``definition_hash``，用于判断"内容是否真的变过"以及幂等发布。运行记录引用
    版本 ID 而非智能体当前配置，保证历史执行的复现与评测对比都对着同一份定义。
    """

    __tablename__ = "t_agent_revision"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 同一智能体内递增的版本号，从 1 开始。
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 取值：draft（草稿）/ published（已发布）。
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    # 完整定义的 JSON 快照。
    definition: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 定义内容的摘要，用于判断是否需要生成新版本。
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_by_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 冗余发布人姓名：版本历史要长期可读，不能因为用户改名或删除就显示空白。
    published_by_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")


class AgentRun(Base):
    """一次智能体执行（一条用户消息触发的一整轮处理）。

    这张表是"可观测性"的主索引：成本、时延、终态动作、校验结果都落在这一行，
    更细的过程分别落在 ``t_agent_step`` 与 ``t_agent_tool_call``。
    时间列不走 Mixin 而手写默认值，是为了让调用方在构造对象时就能带上业务时间，
    不必等 flush 后回读数据库。
    """

    __tablename__ = "t_agent_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    ai_agent_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 本轮实际使用的版本快照，用于复现历史执行。
    agent_revision_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # 若本轮由工作流节点发起，记录所属的工作流运行。
    workflow_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 取值：running / succeeded / failed / interrupted。
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    # 熔断器状态：closed（正常）/ open（已熔断）/ half_open（试探恢复）。
    circuit_breaker_state: Mapped[str] = mapped_column(String(16), nullable=False, default="closed")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 输出校验结论/原因，空表示未校验。
    validation_result: Mapped[str] = mapped_column(String(32), nullable=True)
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 以下三项是本轮用量的汇总，供成本报表直接聚合，勿与步级明细重复累加。
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Numeric(10, 4), nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 终态动作：reply / handoff / fallback / hitl_pending / interrupted / error。
    terminal_action: Mapped[str | None] = mapped_column(String(16), nullable=True)
    handoff_reason: Mapped[str] = mapped_column(Text, nullable=True)
    reply_text: Mapped[str] = mapped_column(Text, nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    trace_data: Mapped[str] = mapped_column(Text, nullable=True)
    #: ``triage_service_request`` 返回的 JSON（意图/紧急度/路由/理由），冗余在运行
    #: 记录上，使路由决策可直接查询，不必解析每一步。
    triage_result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if not self.started_at:
            self.started_at = datetime.utcnow()
        if not self.created_at:
            self.created_at = datetime.utcnow()
        if not self.updated_at:
            self.updated_at = datetime.utcnow()


class AgentStep(Base):
    """执行过程中的单个步骤：一次模型调用、一次工具执行或一次校验。

    ``input_preview`` / ``output_preview`` 只存截断后的预览，完整内容在链路追踪
    系统里；这样调试页面能快速渲染，又不会把大字段撑爆数据库。
    """

    __tablename__ = "t_agent_step"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_run_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    workflow_run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 步骤在本轮内的序号，从 0 开始，便于按顺序回放。
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    # 步骤类型，如 llm_call（模型调用）/ tool_confirmation（工具待确认）/ skill（技能加载）。
    step_type: Mapped[str] = mapped_column(String(64), nullable=False)
    step_code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 取值：running / succeeded / failed / pending（如工具等待人工确认）。
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    input_preview: Mapped[str] = mapped_column(Text, nullable=True)
    output_preview: Mapped[str] = mapped_column(Text, nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentToolCall(Base):
    """一次工具调用的审计记录。

    模型只"提议"调用，真正执行由平台分发；这里记录风险等级与是否需人工确认，
    是排查"AI 做了什么写操作"的第一手证据。写类工具必须带 ``idempotency_key``，
    重复投递时按它去重，避免同一工单被创建两次。
    """

    __tablename__ = "t_agent_tool_call"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_run_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    agent_step_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tool_code: Mapped[str] = mapped_column(String(64), nullable=False)
    # 风险等级：read_only（只读）/ write（有写入副作用）/ destructive（破坏性操作）。
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="read")
    # 是否需要人工确认后才真正执行（写类工具为 True）。
    require_confirm: Mapped[bool] = mapped_column(nullable=False, default=False)
    # 取值：running / succeeded / failed / pending_confirmation（待确认）
    # / denied（被策略拒绝）/ not_found（工具未注册）/ replayed（命中幂等缓存）。
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    arguments_preview: Mapped[str] = mapped_column(Text, nullable=True)
    result_preview: Mapped[str] = mapped_column(Text, nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 写操作的幂等键；重试/补投时据此识别同一请求。
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
