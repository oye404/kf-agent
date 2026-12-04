"""知识库模型：知识库、文档、FAQ、切块与检索日志。

检索链路的数据模型是"知识库 → 文档/FAQ → 切块 → 向量"：

    t_knowledge_base       检索参数（top_k、分数阈值、切块大小、重排条数）
      ├── t_knowledge_document  长文档，按切块规则拆成 chunk 后建向量
      ├── t_knowledge_faq       一问一答，独立维护、可单独启停
      └── t_knowledge_chunk     检索的最小单位，``vector_id`` 指向向量库
    t_knowledge_retrieve_log  每次问答的检索与生成观测数据

``KnowledgeChunk`` 同时挂 ``document_id`` 与 ``faq_id``，两者至多一个非空：FAQ 也会
被切成块参与向量检索，这样检索代码不必为 FAQ 单独写一条分支。
索引是异步的：写入文档/FAQ 时 ``index_status`` 为 pending，建完向量才转 indexed
（内容为空则记 empty），失败信息写入 ``index_error``，因此"文档已保存但搜不到"
要先看这一列。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class KnowledgeBase(Base, AuditMixin):
    """一个知识库及其默认检索/切块参数。

    参数放在库级别而非全局：不同语料的合适切块大小与阈值差别很大，按库配置才能
    避免"一套参数打天下"导致的召回质量参差。
    """

    __tablename__ = "t_knowledge_base"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 知识库类型：document（文档型）/ faq（问答型）。
    knowledge_type: Mapped[str] = mapped_column(String(32), nullable=False, default="document")
    # 默认召回条数。
    default_top_k: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    # 相关度阈值，低于它的切块不进入上下文。
    default_score_threshold: Mapped[float] = mapped_column(nullable=False, default=0.3)
    # 重排后保留条数；0 表示不启用重排（此时直接用向量检索结果）。
    default_rerank_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 切块参数：目标长度、上限、相邻块重叠，单位均为 token。
    chunk_target_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=500)
    chunk_max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=1000)
    chunk_overlap_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    # 回答模式：1=严格（只依据知识库，答不出就兜底）/ 2=辅助（允许模型补充）。
    answer_mode: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 0=启用；非 0=停用。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class KnowledgeDocument(Base, AuditMixin):
    """知识库中的一篇文档；``content`` 是原始全文，切块另存。"""

    __tablename__ = "t_knowledge_document"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 所属目录；为空表示放在根目录（目录本身由资源表承载）。
    directory_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    # 正文格式标识，默认 markdown，影响切块时的标题与段落解析。
    content_type: Mapped[str] = mapped_column(String(32), nullable=False, default="markdown")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 0=启用；非 0=停用。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 索引状态：pending（待建）/ indexed（已完成）/ empty（无可索引内容）。
    index_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 索引失败原因；成功后为空。
    index_error: Mapped[str] = mapped_column(Text, nullable=True)
    # 正文内容的摘要，用于判断内容是否变化、能否跳过重建向量。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")


class KnowledgeFaq(Base, AuditMixin):
    """一组问答对，即 FAQ 页签背后的实体（P2-6）。

    以前 FAQ 只是 ``faq_id=None`` 的一条 ``knowledge_chunk``，导致列表读 JSON 存储、
    导入却写 chunk，两边数据永远对不上。把问答对放进独立的一行后，启停、按问题去重、
    命中计数都能成为真实字段。
    """

    __tablename__ = "t_knowledge_faq"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    directory_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    question: Mapped[str] = mapped_column(String(512), nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # JSON 数组：相似问法，一并建向量以提高召回。
    similar_questions: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # 0=启用，停用取非 0 值。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 索引状态：pending / indexed / empty（与文档含义一致）。
    index_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    index_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 被检索命中并注入上下文的次数，用于评估 FAQ 的实际价值。
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")


class KnowledgeChunk(Base):
    """检索的最小单位：一小段文本及其向量引用。

    软删除用 ``status`` 表示（``2=deleted``）而非物理删除，因为向量库里的条目是按
    ``vector_id`` 异步清理的，先标记后清理可以避免"库里还有、正文已没"的悬空引用。
    """

    __tablename__ = "t_knowledge_chunk"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 来源文档；FAQ 产生的块该列为空。
    document_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 来源 FAQ；文档产生的块该列为空。
    faq_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 块在来源内的序号，从 0 开始。
    chunk_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 内容摘要，用于增量索引时识别未变化的块。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 块类型：text / table / qa 等，影响提示词里的呈现方式。
    chunk_type: Mapped[str] = mapped_column(String(32), nullable=False, default="text")
    # 标题层级路径（如"售后 > 退款 > 时效"），为回答提供章节上下文。
    section_path: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # 生成向量所用的模型配置标识。
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 1=有效，2=已删除（软删除，等待向量库异步清理）。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 向量库中的条目 ID；为空表示尚未建向量。
    vector_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class KnowledgeRetrieveLog(Base):
    """一次检索问答的观测记录。

    保留问题改写前后文本与命中数量，是为了区分"召回不到"与"召回到了但没答好"：
    前者要调切块/阈值，后者要调提示词或换模型。
    """

    __tablename__ = "t_knowledge_retrieve_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 调用来源渠道，默认 im（即时通讯）。
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="im")
    # 业务场景标识，如 search / faq / workflow_node。
    scene: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 同一次请求内多条日志共享，便于串联检索与生成。
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    question: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 多轮对话下改写后的问题；未改写时为空。
    rewrite_question: Mapped[str] = mapped_column(Text, nullable=True)
    answer: Mapped[str] = mapped_column(Text, nullable=True)
    # 回答状态：1 为默认（正常产出）。
    answer_status: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 召回的切块数与其中最高分，用于判断阈值是否合适。
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top_score: Mapped[float] = mapped_column(nullable=False, default=0.0)
    # 实际注入上下文的切块数（可能少于召回数）。
    used_chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    citation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 检索与生成分段的耗时，定位瓶颈用。
    retrieve_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    generate_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
