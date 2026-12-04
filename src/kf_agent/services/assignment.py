"""人工派单：策略选人、离线兜底、超时回收（需求 P1-4）。

后台的"转人工"过去只是一个手工动作：``/conversation/dispatch`` 只翻一下
``service_mode``/``handoff_at``，具体派给谁还得有人去点。本模块补上它背后缺失的服务：

* **策略** —— 在会话所属团队的坐席里按 ``round_robin``（轮询）/ ``least_active``
  （当前会话最少）/ ``skill``（技能匹配）挑人；
* **值班** —— 只有所属团队处于有效排班时间窗内的坐席才可选（完全没有排班的团队
  视为全天可用）；
* **兜底** —— 非值班时段把会话放入团队队列、转成工单或标记为离线留言，
  并通知团队负责人——绝不让会话悬空；
* **回收** —— ``sweep_assignment_timeouts`` 把超过 ``assignment_timeout_seconds``
  仍无人响应的派单收回池中并重新派发。

配置存放在 ``t_dashboard_resource``（``assignment-config``）中，
因此可通过 ``GET/POST /api/dashboard/assignment/config`` 在运行时调整，
无需重启服务。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.domain.conversation_status import ConversationStatus
from kf_agent.models.agent import AIAgent
from kf_agent.models.conversation import Conversation, ConversationEventLog, ConversationTag
from kf_agent.models.message import Message
from kf_agent.models.organization import AgentProfile, AgentTeam
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket
from kf_agent.models.user import User
from kf_agent.services.events import notify_conversation_assignee, notify_user, record_event
from kf_agent.services.participants import join_participant, leave_participants
from kf_agent.services.scheduling import team_duty_map, to_naive_local

STRATEGIES = ("round_robin", "least_active", "skill")
FALLBACK_MODES = ("queue", "ticket", "leave_message")

CONFIG_RESOURCE = "assignment-config"
CURSOR_RESOURCE = "assignment-cursor"

#: 后台历史上用过多种策略写法，这里统一归一到三种标准值，避免脏配置让派单静默失效。
_STRATEGY_ALIASES = {
    "roundrobin": "round_robin",
    "round-robin": "round_robin",
    "polling": "round_robin",
    "轮询": "round_robin",
    "leastactive": "least_active",
    "least-active": "least_active",
    "min_active": "least_active",
    "最少会话": "least_active",
    "skills": "skill",
    "技能匹配": "skill",
}


def normalize_strategy(value: Any, default: str = "least_active") -> str:
    """把任意策略写法归一成标准策略名；无法识别时回落到 ``default``。"""
    raw = str(value or "").strip().lower()
    if raw in STRATEGIES:
        return raw
    return _STRATEGY_ALIASES.get(raw, default)


def normalize_fallback(value: Any, default: str = "queue") -> str:
    """把任意兜底模式写法归一成标准模式名；无法识别时回落到 ``default``。"""
    raw = str(value or "").strip().lower()
    if raw in FALLBACK_MODES:
        return raw
    aliases = {
        "offline_message": "leave_message",
        "message": "leave_message",
        "留言": "leave_message",
        "工单": "ticket",
        "队列": "queue",
    }
    return aliases.get(raw, default)


def _int(value: Any, default: int = 0) -> int:
    """宽松转 int：脏值（None、空串、非数字）一律回落默认值，不抛错。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------------ 配置
@dataclass(slots=True)
class AssignmentConfig:
    """派单配置。

    字段默认值来自代码内的保守选择，``from_payload`` 会优先采用环境配置
    （``settings.assignment_*``），再看请求体覆盖——这样运维可以不改代码就调全局默认，
    而单次调用仍能临时指定策略。
    """

    strategy: str = "least_active"
    fallback_mode: str = "queue"
    fallback_message: str = ""
    timeout_seconds: int = 300
    max_reassign: int = 2
    enabled: bool = True
    team_id: int = 0

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> AssignmentConfig:
        data = payload or {}
        timeout = _int(data.get("timeoutSeconds"), settings.assignment_timeout_seconds)
        max_reassign = _int(data.get("maxReassign"), settings.assignment_max_reassign)
        return cls(
            strategy=normalize_strategy(
                data.get("strategy"), normalize_strategy(settings.assignment_strategy)
            ),
            fallback_mode=normalize_fallback(
                data.get("fallbackMode"), normalize_fallback(settings.assignment_fallback_mode)
            ),
            fallback_message=str(data.get("fallbackMessage") or "")[:500],
            # 负数没有业务含义，统一夹到 0；0 表示"该能力关闭"。
            timeout_seconds=max(timeout, 0),
            max_reassign=max(max_reassign, 0),
            enabled=bool(data.get("enabled", True)),
            team_id=_int(data.get("teamId")),
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "fallbackMode": self.fallback_mode,
            "fallbackMessage": self.fallback_message,
            "timeoutSeconds": self.timeout_seconds,
            "maxReassign": self.max_reassign,
            "enabled": self.enabled,
            "teamId": self.team_id,
        }


async def load_config(session: AsyncSession) -> AssignmentConfig:
    """读取派单配置；记录不存在或 JSON 损坏时返回环境默认值。

    坏配置降级为默认而不是报错，是因为派单发生在"客户正等着"的路径上，
    此时宁可按默认策略派单，也不该让转人工整体失败。
    """
    row = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == CONFIG_RESOURCE,
                DashboardResource.name == "default",
            )
        )
    ).scalars().first()
    if row is None:
        return AssignmentConfig.from_payload(None)
    try:
        payload = json.loads(row.payload or "{}")
    except json.JSONDecodeError:
        payload = {}
    return AssignmentConfig.from_payload(payload)


async def save_config(
    session: AsyncSession, payload: dict[str, Any], *, actor_id: int = 0
) -> AssignmentConfig:
    """写入派单配置（单行 upsert），返回实际生效的配置对象。

    返回的是归一化之后的配置而非原始入参：后台应当显示"系统实际会用的值"，
    这样才能暴露被别名纠正或被夹紧的非法输入。
    """
    config = AssignmentConfig.from_payload(payload)
    row = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == CONFIG_RESOURCE,
                DashboardResource.name == "default",
            )
        )
    ).scalars().first()
    body = json.dumps(config.to_payload(), ensure_ascii=False)
    if row is None:
        row = DashboardResource(
            resource=CONFIG_RESOURCE,
            name="default",
            status=0,
            payload=body,
            create_user_id=actor_id or None,
        )
        session.add(row)
    else:
        row.payload = body
        row.update_user_id = actor_id or None
    await session.flush()
    return config


# ------------------------------------------------------------------------ 选人
@dataclass(slots=True)
class Candidate:
    """一名候选坐席。

    ``score`` 只在技能匹配策略下有意义，其余策略保持 0；``idle`` 来自坐席的
    在线/接待状态，用于在同分候选人之间优先选空闲者。
    """

    profile: AgentProfile
    team_id: int
    active_count: int = 0
    idle: bool = True
    score: int = 0

    @property
    def user_id(self) -> int:
        return int(self.profile.user_id)

    def view(self) -> dict[str, Any]:
        """供派单预览面板展示的驼峰结构。"""
        return {
            "agentId": self.profile.id,
            "userId": self.user_id,
            "name": self.profile.display_name,
            "teamId": self.team_id,
            "activeCount": self.active_count,
            "idle": self.idle,
            "score": self.score,
        }


async def _team_scope(
    session: AsyncSession, conversation: Conversation, config: AssignmentConfig
) -> list[int]:
    """确定会话可被派往的团队，越具体的来源越优先。

    优先级：会话当前团队 > 配置指定的团队 > 智能体绑定的团队。三者都没有时返回空列表，
    表示"不限团队"，由后续候选人筛选在全量坐席里挑。
    """
    if conversation.current_team_id:
        return [int(conversation.current_team_id)]
    if config.team_id:
        return [config.team_id]
    if conversation.ai_agent_id:
        agent = await session.get(AIAgent, int(conversation.ai_agent_id))
        if agent is not None:
            # team_ids 存的是逗号分隔字符串，且历史上混入过全角逗号，先归一化再解析。
            ids = [int(x) for x in str(agent.team_ids or "").replace("，", ",").split(",") if x.strip().isdigit()]
            if ids:
                return ids
    return []


def _parse_skills(raw: str | None) -> set[str]:
    """解析逗号分隔的技能集合，统一小写以便与需求侧做集合交集。"""
    text = str(raw or "").replace("，", ",")
    return {part.strip().lower() for part in text.split(",") if part.strip()}


async def required_skills(
    session: AsyncSession, conversation: Conversation, explicit: Any = None
) -> set[str]:
    """技能匹配策略下，该会话需要哪些技能。

    派单请求显式传入的 id 优先；否则取会话标签——分诊/智能体流程会按主题给会话打标签，
    而坐席的 ``skill_ids`` 存的正是同一套 id 或名称，两者因此可以直接求交集。
    """
    if explicit:
        if isinstance(explicit, list | tuple | set):
            return {str(x).strip().lower() for x in explicit if str(x).strip()}
        return _parse_skills(str(explicit))
    rows = (
        await session.execute(
            select(ConversationTag.tag_id).where(ConversationTag.conversation_id == conversation.id)
        )
    ).scalars().all()
    return {str(tag).lower() for tag in rows if tag}


async def _active_counts(session: AsyncSession, user_ids: list[int]) -> dict[int, int]:
    """统计每位坐席当前在办的会话数，作为负载依据。

    只计人工接待（``service_mode == 2``）且处于待接入/处理中的会话；
    已关闭与仍在 AI 接待的会话都不占人力。
    """
    if not user_ids:
        return {}
    rows = (
        await session.execute(
            select(Conversation.current_assignee_id, func.count())
            .where(
                Conversation.current_assignee_id.in_(user_ids),
                Conversation.service_mode == 2,
                Conversation.status.in_(
                    (ConversationStatus.PENDING, ConversationStatus.ACTIVE)
                ),
            )
            .group_by(Conversation.current_assignee_id)
        )
    ).all()
    return {int(uid): int(total) for uid, total in rows if uid}


async def _candidates(
    session: AsyncSession,
    *,
    team_ids: list[int],
    exclude_user_ids: set[int],
    at: datetime,
) -> list[Candidate]:
    """筛出所有"当前可接单"的坐席。

    依次过滤：开启自动派单且账号正常 -> 在目标团队内 -> 不在排除名单 ->
    所属团队值班 -> 未超出最大并发。任何一步都可能把候选清空，
    此时上层走兜底而不是硬塞给某个不在岗的人。
    """
    rows = (
        await session.execute(
            select(AgentProfile, User)
            .join(User, User.id == AgentProfile.user_id)
            .where(
                AgentProfile.auto_assign_enabled.is_(True),
                User.status == 0,
            )
        )
    ).all()
    profiles = [(profile, user) for profile, user in rows]
    if team_ids:
        profiles = [
            (profile, user) for profile, user in profiles if int(profile.team_id) in team_ids
        ]
    counts = await _active_counts(session, [int(p.user_id) for p, _ in profiles])

    scoped_teams = team_ids or sorted({int(p.team_id) for p, _ in profiles if p.team_id})
    duty = await team_duty_map(session, scoped_teams, at=at)

    candidates: list[Candidate] = []
    for profile, _user in profiles:
        user_id = int(profile.user_id)
        if user_id in exclude_user_ids:
            continue
        team_id = int(profile.team_id or 0)
        # 团队为 0 表示"尚未编入任何团队"：既不能被无关团队的不值班状态误伤，
        # 也不能被当作在值班——直接跳过值班判断，交由并发与优先级决定。
        if team_id and duty.get(team_id) is False:
            continue
        active = counts.get(user_id, 0)
        limit = int(profile.max_concurrent_count or 0)
        # limit 为 0 表示不设上限。
        if limit > 0 and active >= limit:
            continue
        candidates.append(
            Candidate(
                profile=profile,
                team_id=team_id,
                active_count=active,
                idle=int(profile.service_status) == 0,
            )
        )
    return candidates


async def _round_robin_cursor(session: AsyncSession, key: str) -> int:
    """读取轮询游标（上一次被派到的 userId）；不存在或损坏时返回 0。"""
    row = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == CURSOR_RESOURCE,
                DashboardResource.name == key,
            )
        )
    ).scalars().first()
    if row is None:
        return 0
    try:
        return _int(json.loads(row.payload or "{}").get("lastUserId"))
    except json.JSONDecodeError:
        return 0


async def _advance_round_robin_cursor(session: AsyncSession, key: str, user_id: int) -> None:
    """推进轮询游标。

    游标按团队组合分 key 存储：不同团队各自的轮询节奏互不干扰，
    用同一游标会让某个团队长期"继承"另一个团队的轮次位置。
    """
    row = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == CURSOR_RESOURCE,
                DashboardResource.name == key,
            )
        )
    ).scalars().first()
    body = json.dumps({"lastUserId": int(user_id)}, ensure_ascii=False)
    if row is None:
        session.add(
            DashboardResource(resource=CURSOR_RESOURCE, name=key, status=0, payload=body)
        )
    else:
        row.payload = body
    await session.flush()


def _rank(
    candidates: list[Candidate], *, strategy: str, cursor: int = 0
) -> list[Candidate]:
    """按策略给候选人排序，返回有序列表。

    技能策略有一个重要回退：若没有任何候选人技能分大于 0（谁都不匹配），
    就退化为"最少会话"而不是返回空——宁可派给一个不匹配但在岗的人，
    也不要让客户无人接待。这是有意的取舍，不是遗漏。
    """
    if strategy == "skill":
        best = max((c.score for c in candidates), default=0)
        if best > 0:
            return sorted(
                (c for c in candidates if c.score > 0),
                key=lambda c: (-c.score, not c.idle, c.active_count, -c.profile.priority_level, c.user_id),
            )
        strategy = "least_active"
    if strategy == "round_robin":
        # 以 user_id 排序保证轮询顺序稳定；游标之后的人优先，形成"环"。
        ordered = sorted(candidates, key=lambda c: (not c.idle, c.user_id))
        if cursor:
            after = [c for c in ordered if c.user_id > cursor]
            return after + [c for c in ordered if c.user_id <= cursor]
        return ordered
    return sorted(
        candidates,
        key=lambda c: (c.active_count, not c.idle, -c.profile.priority_level, c.user_id),
    )


async def pick_assignee(
    session: AsyncSession,
    conversation: Conversation,
    *,
    config: AssignmentConfig | None = None,
    strategy: str | None = None,
    at: datetime | None = None,
    exclude_user_ids: set[int] | None = None,
    skills: Any = None,
) -> Candidate | None:
    """选出一名坐席；无人值班或无人可达时返回 ``None``。

    返回 ``None`` 是正常结果而非异常：调用方据此走离线兜底。
    """
    config = config or await load_config(session)
    if not config.enabled:
        return None
    chosen_strategy = normalize_strategy(strategy, config.strategy)
    moment = at or datetime.now()
    team_ids = await _team_scope(session, conversation, config)
    candidates = await _candidates(
        session,
        team_ids=team_ids,
        exclude_user_ids=set(exclude_user_ids or ()),
        at=moment,
    )
    if not candidates:
        return None

    if chosen_strategy == "skill":
        wanted = await required_skills(session, conversation, skills)
        if wanted:
            # 技能分 = 需求技能与坐席技能的集合交集大小；完全匹配者为最高分。
            for candidate in candidates:
                candidate.score = len(wanted & _parse_skills(candidate.profile.skill_ids))

    cursor = 0
    if chosen_strategy == "round_robin":
        key = "teams-" + "-".join(str(t) for t in sorted(team_ids)) if team_ids else "all"
        cursor = await _round_robin_cursor(session, key)

    ranked = _rank(candidates, strategy=chosen_strategy, cursor=cursor)
    return ranked[0] if ranked else None


async def preview_candidates(
    session: AsyncSession,
    conversation: Conversation,
    *,
    config: AssignmentConfig | None = None,
    at: datetime | None = None,
    skills: Any = None,
) -> list[dict[str, Any]]:
    """列出按配置策略排序的候选人，供派单预览面板使用。

    与 ``pick_assignee`` 的差别在于这里不排除任何人、也不考虑轮询游标——预览要展示
    "全部可选项"，而不是"下一个会被选中的那个"。
    """
    config = config or await load_config(session)
    moment = at or datetime.now()
    team_ids = await _team_scope(session, conversation, config)
    candidates = await _candidates(
        session, team_ids=team_ids, exclude_user_ids=set(), at=moment
    )
    wanted = await required_skills(session, conversation, skills)
    if wanted:
        for candidate in candidates:
            candidate.score = len(wanted & _parse_skills(candidate.profile.skill_ids))
    ranked = _rank(candidates, strategy=config.strategy)
    return [candidate.view() for candidate in ranked]


# ------------------------------------------------------------------------ 派单
async def _apply_assignment(
    session: AsyncSession,
    conversation: Conversation,
    *,
    user_id: int,
    team_id: int,
    strategy: str,
    reason: str,
    actor_id: int = 0,
    source: str = "auto",
    detail: dict[str, Any] | None = None,
    notify: bool = True,
    reset_handoff_at: bool = False,
) -> dict[str, Any]:
    """真正落实一次派单：改会话状态、登记参与者、写事件、发通知。

    这是唯一的"派单副作用集中点"——所有策略最终都汇聚到这里，
    保证事件日志与通知不会因为走了不同分支而漏记。

    ``reset_handoff_at`` 决定是否重置响应计时：手工派单与超时重派都要重置
    （各自开启一个新的响应窗口），而普通自动派单保留原始时间以便统计真实等待时长。
    """
    previous = int(conversation.current_assignee_id or 0)
    conversation.current_assignee_id = int(user_id)
    if team_id:
        conversation.current_team_id = int(team_id)
    conversation.status = ConversationStatus.ACTIVE
    conversation.service_mode = 2
    if reset_handoff_at or conversation.handoff_at is None:
        conversation.handoff_at = datetime.now(UTC)
    await join_participant(
        session,
        conversation.id,
        participant_type="agent",
        participant_id=int(user_id),
    )
    await record_event(
        session,
        conversation_id=conversation.id,
        event_type="assigned",
        operator_type="agent" if actor_id else "system",
        operator_id=actor_id,
        content=f"assignee={user_id}",
        payload={
            "assigneeId": int(user_id),
            "previousAssigneeId": previous,
            "teamId": int(team_id or 0),
            "strategy": strategy,
            "source": source,
            "reason": reason,
            **(detail or {}),
        },
    )
    if notify:
        await notify_conversation_assignee(
            session,
            conversation.id,
            title="有新的会话分配给您",
            content=conversation.last_message_summary or "",
            )
    await session.flush()
    return {
        "assigned": True,
        "assigneeId": int(user_id),
        "teamId": int(team_id or 0),
        "strategy": strategy,
        "source": source,
        "reason": reason,
        "fallback": "",
    }


async def _fallback_recipients(session: AsyncSession, team_id: int) -> list[int]:
    """确定离线兜底的通知对象。

    优先通知团队负责人；没有负责人时退而通知团队中"愿意接收离线消息"的坐席，
    并截断到 10 人——全团队群发会让每个坐席都被大量低优先级通知淹没。
    """
    team = await session.get(AgentTeam, int(team_id)) if team_id else None
    if team is not None and team.leader_user_id:
        return [int(team.leader_user_id)]
    if not team_id:
        return []
    rows = (
        await session.execute(
            select(AgentProfile.user_id).where(
                AgentProfile.team_id == int(team_id),
                AgentProfile.receive_offline_message.is_(True),
            )
        )
    ).scalars().all()
    return [int(uid) for uid in rows[:10] if uid]


async def _apply_fallback(
    session: AsyncSession,
    conversation: Conversation,
    *,
    config: AssignmentConfig,
    team_id: int,
    reason: str,
    actor_id: int = 0,
    notify: bool = True,
) -> dict[str, Any]:
    """无人可派时的兜底处理：放入队列 / 转工单 / 记为离线留言。

    三种模式共用同一套副作用（转待接入、清空坐席、记录事件、通知负责人），
    区别只在"是否额外建工单"与通知文案。``queue`` 与 ``leave_message`` 的数据形态
    其实相同，差异体现在通知文案与前端提示上。
    """
    conversation.status = ConversationStatus.PENDING
    conversation.service_mode = 2
    conversation.current_assignee_id = None
    if team_id:
        conversation.current_team_id = int(team_id)
    if conversation.handoff_at is None:
        conversation.handoff_at = datetime.now(UTC)

    ticket_id = 0
    mode = config.fallback_mode
    if mode == "ticket":
        summary = (
            conversation.last_message_summary or conversation.customer_name or conversation.id
        )
        # 工单号用"日期 + 4 位随机十六进制"：单日量级下碰撞概率极低，且便于人工识别日期。
        ticket = Ticket(
            ticket_no=f"T{datetime.now():%Y%m%d}{uuid.uuid4().hex[:4].upper()}",
            title=f"离线转人工：{summary}"[:256],
            description=config.fallback_message or reason,
            source="conversation",
            customer_id=conversation.customer_id,
            conversation_id=conversation.id,
            status="pending",
            )
        session.add(ticket)
        await session.flush()
        ticket_id = ticket.id

    await record_event(
        session,
        conversation_id=conversation.id,
        event_type="handoff_queued",
        operator_type="agent" if actor_id else "system",
        operator_id=actor_id,
        content=reason,
        payload={
            "fallback": mode,
            "teamId": int(team_id or 0),
            "ticketId": ticket_id,
            "message": config.fallback_message,
            "reason": reason,
        },
    )
    if notify:
        title = {
            "ticket": "有会话转入离线工单",
            "leave_message": "有客户在离线时间留言",
        }.get(mode, "有会话等待接入（非排班时间）")
        for user_id in await _fallback_recipients(session, team_id):
            await notify_user(
                session,
                user_id=user_id,
                title=title,
                content=conversation.last_message_summary or config.fallback_message or "",
                notification_type="conversation",
                biz_type="conversation",
                biz_id=conversation.id,
                action_url=f"/dashboard/conversations?id={conversation.id}",
                    )
    await session.flush()
    return {
        "assigned": False,
        "assigneeId": 0,
        "teamId": int(team_id or 0),
        "strategy": config.strategy,
        "source": "",
        "reason": reason,
        "fallback": mode,
        "ticketId": ticket_id,
    }


async def assign_conversation(
    session: AsyncSession,
    conversation: Conversation,
    *,
    assignee_id: int = 0,
    strategy: str | None = None,
    actor_id: int = 0,
    reason: str = "",
    at: datetime | None = None,
    exclude_user_ids: set[int] | None = None,
    skills: Any = None,
    source: str = "auto",
    notify: bool = True,
    reset_handoff_at: bool = False,
) -> dict[str, Any]:
    """派单给人工；无人值班时转入离线队列。

    ``assignee_id`` 是**用户 id**（即 ``current_assignee_id`` 存储的、通知铃铛寻址的那个 id），
    不是坐席档案 id。手工指定的人选会跳过策略与值班判断——
    主管有权把会话交给任何他想交的人，包括不在排班表里的人。
    """
    config = await load_config(session)
    team_ids = await _team_scope(session, conversation, config)
    default_team = int(conversation.current_team_id or (team_ids[0] if team_ids else config.team_id or 0))

    if assignee_id:
        profile = (
            await session.execute(
                select(AgentProfile).where(AgentProfile.user_id == int(assignee_id))
            )
        ).scalars().first()
        # 找不到坐席档案时仍按默认团队落库：允许给未建档的账号手工派单，
        # 但团队归因会退化为会话/配置层的默认值。
        team_id = int(profile.team_id) if profile is not None else default_team
        return await _apply_assignment(
            session,
            conversation,
            user_id=int(assignee_id),
            team_id=team_id,
            strategy="manual",
            reason=reason or "manual",
            actor_id=actor_id,
            source=source,
            notify=notify,
            reset_handoff_at=True,
        )

    choice = await pick_assignee(
        session,
        conversation,
        config=config,
        strategy=strategy,
        at=at,
        exclude_user_ids=exclude_user_ids,
        skills=skills,
    )
    if choice is None:
        return await _apply_fallback(
            session,
            conversation,
            config=config,
            team_id=default_team,
            reason=reason or "no_on_duty_agent",
            actor_id=actor_id,
            notify=notify,
        )

    chosen_strategy = normalize_strategy(strategy, config.strategy)
    if chosen_strategy == "round_robin":
        key = (
            "teams-" + "-".join(str(t) for t in sorted(team_ids))
            if team_ids
            else "all"
        )
        await _advance_round_robin_cursor(session, key, choice.user_id)

    detail = {
        "activeCount": choice.active_count,
        "skillScore": choice.score,
    }
    return await _apply_assignment(
        session,
        conversation,
        user_id=choice.user_id,
        team_id=choice.team_id,
        strategy=chosen_strategy,
        reason=reason or "auto_dispatch",
        actor_id=actor_id,
        source=source,
        detail=detail,
        notify=notify,
        reset_handoff_at=reset_handoff_at,
    )


async def handle_ai_handoff(
    session: AsyncSession,
    conversation: Conversation,
    *,
    reason: str = "",
    actor_id: int = 0,
    at: datetime | None = None,
    notify: bool = True,
) -> dict[str, Any]:
    """AI 请求转人工：切到人工接待模式并派单。

    已经是人工接待且有坐席的会话直接返回既有分配，不重复派单——
    重复派单会把正在处理的会话从坐席手里夺走。
    """
    if conversation.service_mode == 2 and conversation.current_assignee_id:
        return {
            "assigned": True,
            "assigneeId": int(conversation.current_assignee_id),
            "teamId": int(conversation.current_team_id or 0),
            "strategy": "existing",
            "reason": "already_assigned",
            "fallback": "",
        }
    conversation.service_mode = 2
    conversation.status = ConversationStatus.PENDING
    if conversation.handoff_at is None:
        conversation.handoff_at = datetime.now(UTC)
    conversation.handoff_reason = str(reason or "ai_handoff")[:256]
    await record_event(
        session,
        conversation_id=conversation.id,
        event_type="handoff",
        operator_type="ai",
        operator_id=0,
        content=conversation.handoff_reason,
        payload={"reason": reason, "source": "ai"},
    )
    return await assign_conversation(
        session,
        conversation,
        reason=conversation.handoff_reason,
        source="ai_handoff",
        at=at,
        notify=notify,
    )


# ------------------------------------------------------------------------ 回收
def _naive(value: datetime | None) -> datetime | None:
    """统一转无时区本地时间，供与库里无时区时间列比较；None 原样透传。"""
    return to_naive_local(value) if value is not None else None


async def _agent_replied_since(
    session: AsyncSession, conversation_id: int, since: datetime | None
) -> bool:
    """判断 ``since`` 之后坐席是否发过消息。

    ``since`` 为 None 时只要有任意坐席消息即视为已响应——没有起始时间就无法
    界定"超时"，此时宁可认为有人处理过，避免误回收正在进行的会话。
    """
    stamps = (
        await session.execute(
            select(Message.created_at).where(
                Message.conversation_id == int(conversation_id),
                Message.sender_type == "agent",
            )
        )
    ).scalars().all()
    if not stamps:
        return False
    if since is None:
        return True
    since_naive = _naive(since)
    return any(stamp is not None and _naive(stamp) >= since_naive for stamp in stamps)


async def _timeout_events(session: AsyncSession, conversation_id: int) -> int:
    """统计该会话历史上被判定超时的次数，用于判断是否达到重派上限。"""
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(ConversationEventLog)
                .where(
                    ConversationEventLog.conversation_id == int(conversation_id),
                    ConversationEventLog.event_type == "assignment_timeout",
                )
            )
        ).scalar()
        or 0
    )


async def sweep_assignment_timeouts(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = 50,
    notify: bool = True,
) -> dict[str, Any]:
    """回收无人响应的派单并重新派发。

    判定为"过期"需同时满足：处于人工接待、有坐席、``handoff_at`` 早于配置的超时时长、
    且此后没有任何坐席消息。超过 ``max_reassign`` 次回收后转入队列，
    而不是无限来回弹——反复派发会让客户看到会话在多个坐席间"跳"，体验比等待更差。

    ``limit`` 限制单批处理量，避免一次定时任务扫全表把数据库压住；
    未处理完的会话会在下一个周期继续被扫描。
    """
    config = await load_config(session)
    if not config.enabled or config.timeout_seconds <= 0:
        return {"reclaimed": 0, "queued": 0, "checked": 0}
    moment = now or datetime.now()
    cutoff = moment - timedelta(seconds=config.timeout_seconds)

    rows = (
        (
            await session.execute(
                select(Conversation)
                .where(
                    Conversation.service_mode == 2,
                    Conversation.status == ConversationStatus.ACTIVE,
                    Conversation.current_assignee_id.is_not(None),
                    Conversation.handoff_at.is_not(None),
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    reclaimed = 0
    queued = 0
    for conversation in rows:
        handoff = _naive(conversation.handoff_at)
        if handoff is None or handoff > _naive(cutoff):
            continue
        if await _agent_replied_since(session, conversation.id, conversation.handoff_at):
            continue
        previous = int(conversation.current_assignee_id or 0)
        await record_event(
            session,
            conversation_id=conversation.id,
            event_type="assignment_timeout",
            operator_type="system",
            content=f"assignee={previous}",
            payload={"previousAssigneeId": previous, "handoffAt": conversation.handoff_at.isoformat()},
            )
        # 先让原坐席"离开"会话并清空归属，再重派；否则重派可能又把会话分回同一个人。
        await leave_participants(session, conversation.id, participant_type="agent")
        conversation.current_assignee_id = None
        await session.flush()
        # 注意这里判断的是 > 而不是 >=：第 max_reassign 次超时仍允许重派一次，
        # 超出后才落到队列。
        if await _timeout_events(session, conversation.id) > config.max_reassign:
            queued += 1
            await _apply_fallback(
                session,
                conversation,
                config=config,
                team_id=int(conversation.current_team_id or 0),
                reason="reassign_exhausted",
                notify=notify,
            )
            continue
        result = await assign_conversation(
            session,
            conversation,
            reason="timeout_reassign",
            exclude_user_ids={previous},
            source="timeout_reassign",
            notify=notify,
            reset_handoff_at=True,
        )
        reclaimed += 1 if result.get("assigned") else 0
        queued += 0 if result.get("assigned") else 1
    return {"reclaimed": reclaimed, "queued": queued, "checked": len(rows)}


__all__ = [
    "AssignmentConfig",
    "Candidate",
    "assign_conversation",
    "handle_ai_handoff",
    "load_config",
    "pick_assignee",
    "preview_candidates",
    "required_skills",
    "save_config",
    "sweep_assignment_timeouts",
]
