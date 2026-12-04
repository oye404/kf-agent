"""判定某个会话本轮是否允许由 AI 作答（与 agent-desk 行为对齐）。

两个互相独立的问题，必须按顺序问：

1. ``can_reply``：这个会话**允不允许** AI 回答？
   员工已接手（``handoff_at`` / ``current_assignee_id``）、会话已关闭、
   或任一侧被配置成"仅人工"，都属于不允许。

2. ``rollout_eligible``：这个会话有没有落在灰度发布范围内？
   agent-desk 用 ``渠道 + 会话 + 智能体`` 三元组做哈希分桶，
   保证同一个客户在整个会话周期里稳定地"在灰度内"或"在灰度外"，
   而不是每来一条消息就随机抽一次。

这两条在 Python 重写版里曾经都缺失，导致两个真实故障：员工接手后机器人还在抢答；
后台配置的灰度比例完全不生效。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from kf_agent.domain.conversation_status import ConversationStatus

#: 服务模式为"仅人工"（对应 Go 侧 IMConversationServiceModeHumanOnly）。
SERVICE_MODE_HUMAN_ONLY = 2

#: 智能体状态：0 表示启用——本项目的状态列统一沿用 0=正常 的约定。
AGENT_STATUS_ENABLED = 0


def normalized_rollout_percent(percent: int | None) -> int:
    """把灰度比例归一到 1..100，缺失或异常值视为 100。

    为什么要"异常值当作 100"而不是 0：``previous_*`` 这类字段在灰度调整过程中
    会被写成空值或 0，如果按 0 理解，等于把所有历史智能体一次性关停。
    这里沿用 Go 侧的归一规则（``<=0 或 >100 都当 100``），宁可多放量也不误停。
    """
    value = int(percent or 0)
    if value <= 0 or value > 100:
        return 100
    return value


def rollout_bucket(seed: str) -> int:
    """把种子字符串映射到稳定的 0..99 桶号。

    取 sha256 前 8 字节按大端解释再对 100 取模，与 Go 实现逐位对齐——
    两侧必须算出同一个桶，否则灰度比例在迁移期间会漂移。
    """
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % 100


def rollout_eligible(
    *,
    conversation_id: int,
    channel_id: int | None,
    agent_id: int,
    agent_percent: int | None,
    channel_percent: int | None,
) -> bool:
    """对单个会话给出稳定的灰度判定。

    智能体与渠道各自有灰度比例时取较小值：两者是"与"关系，
    任何一侧没放开，这个会话就不该进灰度。
    """
    percent = normalized_rollout_percent(agent_percent)
    if channel_id:
        percent = min(percent, normalized_rollout_percent(channel_percent))
    if percent >= 100:
        return True
    # 没有会话 id 就无法保证稳定性（每次算出来可能不同），保守判定为不进入灰度。
    if conversation_id <= 0:
        return False
    seed = (
        f"channel={int(channel_id or 0)};"
        f"conversation={int(conversation_id)};"
        f"agent={int(agent_id or 0)}"
    )
    return rollout_bucket(seed) < percent


@dataclass(frozen=True)
class ReplyDecision:
    allowed: bool   # 是否允许 AI 作答
    reason: str     # 判定依据代码，写进日志便于排查"为什么没回"

    def __bool__(self) -> bool:  # 让调用方可以直接写 if decision:
        return self.allowed


def can_reply(conversation: Any, agent: Any | None) -> ReplyDecision:
    """不查库的轻量资格判定。

    ``conversation`` 与 ``agent`` 是 ORM 行对象（或任何具备同名属性的对象）。
    由于调用方传进来的必然是客户消息，这里不再重复校验发送者类型。

    判定顺序按"成本从低到高、影响从大到小"排列，命中即返回，
    避免为了一个已关闭的会话去查智能体配置。
    """
    if conversation is None:
        return ReplyDecision(False, "conversation_missing")

    status = int(getattr(conversation, "status", 0) or 0)
    if status == ConversationStatus.CLOSED:
        return ReplyDecision(False, "conversation_closed")

    # 会话级"仅人工"：这是最强的人工接管信号。
    service_mode = int(getattr(conversation, "service_mode", 0) or 0)
    if service_mode == SERVICE_MODE_HUMAN_ONLY:
        return ReplyDecision(False, "human_service")

    # 已发生过转人工：一旦转出，AI 就不再插手这个会话。
    if getattr(conversation, "handoff_at", None) is not None:
        return ReplyDecision(False, "handoff")

    # 已分配给具体坐席：会话所有权已经转移。
    if int(getattr(conversation, "current_assignee_id", 0) or 0) > 0:
        return ReplyDecision(False, "assigned")

    if agent is None:
        # 没有绑定智能体时保持历史行为（图会用通用提示词兜底），
        # 这里只有"仅人工"会话需要拦截，已在上面处理过了。
        return ReplyDecision(True, "no_agent")

    if int(getattr(agent, "status", AGENT_STATUS_ENABLED) or 0) != AGENT_STATUS_ENABLED:
        return ReplyDecision(False, "agent_disabled")

    if int(getattr(agent, "service_mode", 0) or 0) == SERVICE_MODE_HUMAN_ONLY:
        return ReplyDecision(False, "agent_human_only")

    return ReplyDecision(True, "ok")


def eligible_for_turn(conversation: Any, agent: Any | None, channel: Any | None) -> ReplyDecision:
    """完整判定：先看是否允许作答，再看是否落在灰度范围内。"""
    decision = can_reply(conversation, agent)
    if not decision:
        return decision

    agent_percent = getattr(agent, "rollout_percent", None) if agent is not None else None
    channel_percent = getattr(channel, "ai_agent_rollout_percent", None) if channel is not None else None
    if not rollout_eligible(
        conversation_id=int(getattr(conversation, "id", 0) or 0),
        channel_id=getattr(conversation, "channel_id", None),
        agent_id=int(getattr(agent, "id", 0) or 0) if agent is not None else 0,
        agent_percent=agent_percent,
        channel_percent=channel_percent,
    ):
        return ReplyDecision(False, "rollout_excluded")
    return ReplyDecision(True, "ok")
