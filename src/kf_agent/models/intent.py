"""意图识别日志。

消息进入后先做意图分类，再决定路由（AI 作答、查订单、转人工……）。每一级分类器
的结果都落一行，便于复盘"为什么这条消息走了这条路"：

* ``level`` 记录是哪一级判定的——规则（快、便宜、可解释）、模型（准、但贵）、
  兜底（前两级都没结论）；
* ``fallback_reason`` 只在兜底时填写，说明前两级为何失效；
* ``confidence`` 只保留高/中/低三档，下游路由也只按档位决策。
"""

from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import Base, TimestampMixin


class IntentLog(Base, TimestampMixin):
    """一条消息的意图识别结果。"""

    __tablename__ = "t_intent_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 判定级别：L1_rule（规则）/ L2_llm（模型）/ fallback（兜底）
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    intent: Mapped[str] = mapped_column(String(32), nullable=False)
    # 置信档位：high / medium / low
    confidence: Mapped[str] = mapped_column(String(8), nullable=False)
    # 抽取到的实体（订单号、手机号等），结构随意图而变。
    extracted_entities: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # 模型给出的判定理由，规则与兜底路径通常为空。
    reasoning: Mapped[str] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 走兜底时记录原因；正常判定为空。
    fallback_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
