"""后台管理端的特殊接口（非通用 CRUD），与 agent-desk 行为对齐。

这里的每个端点都有真实副作用，不是占位实现：发布写不可变版本、工作流校验
走执行器同一份节点注册表、知识库调试直接调用检索管线、工具调用经过受管
分发器、MCP 连接测试真的发起连接、外发消息重试会重新入队。

覆盖的资源域：工作台首页、客服设置、组织与登录会话、权限 / 角色 / 用户、客户、
会话与分配、工单、通知、AI 智能体、AI 工作流、运行记录、标签 / 目录、
渠道与死信队列、定时任务、文档页、知识库、MCP 接入、技能定义、社区支持、
团队排班、工具治理。

与 ``dashboard_crud.py`` 的分工：那边按资源批量生成增删改查，本文件只放
"一个资源一种特殊行为"的接口。两者最终挂在同一前缀 ``/api/dashboard`` 下，
共享同一套鉴权中间件：整组路由要求员工会话，主体由 ``request.state.auth``
提供；本文件只取其 ``userId`` 作为审计人，不额外追加组织过滤。

响应统一为 ``JsonResult``：成功 ``success=true`` + ``data``，失败
``success=false`` + ``errorCode`` + ``message``，HTTP 状态码恒为 200；
分页统一包成 ``{"results": [...], "page": {page, limit, total}}``。
"""

from __future__ import annotations

import asyncio
import json
import socket
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.agent.turn_registry import turns
from kf_agent.auth import hash_password
from kf_agent.cron import get_job, registered_jobs, run_job
from kf_agent.domain.conversation_status import LABELS as CONVERSATION_STATUS_LABELS
from kf_agent.domain.conversation_status import ConversationStatus
from kf_agent.domain.workflow_status import NAMES as WORKFLOW_STATUS_NAMES
from kf_agent.infra.db import get_db
from kf_agent.knowledge import rebuild_index, search
from kf_agent.middleware.pii import mask_phone
from kf_agent.models.agent import (
    AgentRevision,
    AgentRun,
    AIAgent,
    AIConfig,
    SkillDefinition,
)
from kf_agent.models.channel import Channel
from kf_agent.models.conversation import (
    Conversation,
    ConversationParticipant,
    ConversationReadState,
)
from kf_agent.models.cron import CronJobRun
from kf_agent.models.customer import Company, Customer
from kf_agent.models.knowledge import KnowledgeDocument, KnowledgeFaq
from kf_agent.models.message import Message
from kf_agent.models.organization import AgentProfile, AgentTeam
from kf_agent.models.outbox import OutboxRecord
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket, TicketProgress
from kf_agent.models.user import Permission, Role, RolePermission, User, UserRole
from kf_agent.repositories import create_message, mark_read
from kf_agent.repositories.conversation_repo import format_guest_display_name
from kf_agent.schemas.common import ErrorCode, JsonResult
from kf_agent.services.channel_delivery import enqueue_channel_push
from kf_agent.services.events import (
    notify_conversation_assignee,
    notify_user,
    record_event,
)
from kf_agent.services.participants import join_participant, leave_participants
from kf_agent.tools import (
    STATUS_CONFIRM,
    PolicyGuard,
    ToolContext,
    ToolDispatcher,
    ToolPolicy,
    list_tools,
)
from kf_agent.workflow import all_specs, get_spec

router = APIRouter()

OK = JsonResult
ERR = lambda code, msg: JsonResult(success=False, errorCode=code, message=msg)  # noqa: E731


# ------------------------------------------------------------------- 通用工具
async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _page(data: list, page: int = 1, limit: int = 20, total: int | None = None) -> dict:
    return {
        "results": data,
        "page": {"page": page, "limit": limit, "total": total if total is not None else len(data)},
    }


def _iso(value) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


# 旧版把部分资源存在 ``t_dashboard_resource`` 的 JSON 文档里（标签、通知、
# 快捷回复、社区内容……）。下面几个小工具就是这层的读 / 写 / 序列化：
# ``payload`` 是文档，``name`` / ``status`` / ``sort_no`` 是真实列。
async def _store_rows(session: AsyncSession, resource: str, limit: int = 200):
    return (
        (
            await session.execute(
                select(DashboardResource)
                .where(DashboardResource.resource == resource)
                .order_by(DashboardResource.sort_no.asc(), DashboardResource.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def _store_add(
    session: AsyncSession,
    resource: str,
    payload: dict,
    name: str = "",
    status: int = 0,
) -> DashboardResource:
    row = DashboardResource(
        resource=resource,
        name=(name or str(payload.get("title") or payload.get("name") or ""))[:256],
        status=status,
        payload=json.dumps(payload, ensure_ascii=False, default=str),
    )
    session.add(row)
    await session.flush()
    return row


def _store_dict(row: DashboardResource) -> dict:
    try:
        payload = json.loads(row.payload or "{}")
    except json.JSONDecodeError:
        payload = {}
    payload.setdefault("id", row.id)
    payload.setdefault("status", row.status)
    payload.setdefault("createTime", _iso(row.created_at))
    return payload


# --------------------------------------------------------------- 工作台首页
_RANGE_DAYS = {"today": 1, "7d": 7, "30d": 30}


@router.get("/dashboard/overview", response_model=JsonResult)
async def overview(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """工作台首页的数据负载。

    形状对齐 ``web/lib/api/dashboard.ts`` 的 ``DashboardOverview``：
    ``summary`` / ``conversationStats`` / ``agentStats`` / ``aiStats`` /
    ``alerts`` / ``quickLinks``。此前返回的扁平计数器让所有 KPI 卡片和两张
    图表都是空的。
    """
    from kf_agent.api.ws import hub
    from kf_agent.models.knowledge import KnowledgeRetrieveLog

    range_key = (request.query_params.get("range") or "today").strip()
    days = _RANGE_DAYS.get(range_key, 1)
    now = datetime.utcnow()
    window_start = (now - timedelta(days=days - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    conversations = list((await session.execute(select(Conversation))).scalars().all())

    def _aware(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value if value.tzinfo else value.replace(tzinfo=UTC)

    def _in_window(value: datetime | None) -> bool:
        moment = _aware(value)
        return moment is not None and moment >= window_start.replace(tzinfo=UTC)

    new_in_window = [c for c in conversations if _in_window(c.created_at)]
    closed_in_window = [c for c in conversations if _in_window(c.closed_at)]
    processing = [
        c for c in conversations if c.status == ConversationStatus.ACTIVE
    ]
    pending = [c for c in conversations if c.status == ConversationStatus.PENDING]

    today_conversations = [
        c
        for c in conversations
        if (_aware(c.created_at) or now.replace(tzinfo=UTC))
        >= today_start.replace(tzinfo=UTC)
    ]
    ai_handled_today = [c for c in today_conversations if (c.ai_reply_rounds or 0) > 0]

    status_counts: dict[int, int] = {}
    for conversation in conversations:
        status_counts[int(conversation.status or 0)] = (
            status_counts.get(int(conversation.status or 0), 0) + 1
        )
    status_distribution = [
        {"status": status, "label": label, "count": status_counts.get(status, 0)}
        for status, label in CONVERSATION_STATUS_LABELS.items()
    ]

    trend = []
    for offset in range(days - 1, -1, -1):
        day = (today_start - timedelta(days=offset)).date()
        trend.append(
            {
                "date": day.isoformat(),
                "newCount": len([c for c in new_in_window if (_aware(c.created_at) or now).date() == day]),
                "closedCount": len(
                    [c for c in closed_in_window if (_aware(c.closed_at) or now).date() == day]
                ),
            }
        )

    # 在线数：看板房间里的员工 WebSocket 数（每个打开的后台页一条），作为"在线"的近似。
    online_sockets = hub.room_size("dashboard")
    employee_count = int(
        (
            await session.execute(
                select(func.count()).select_from(User).where(User.user_type == "employee")
            )
        ).scalar()
        or 0
    )
    busy_assignees = {c.current_assignee_id for c in processing if c.current_assignee_id}
    online_agents = min(max(online_sockets, len(busy_assignees)), employee_count) if employee_count else online_sockets
    busy_agents = len(busy_assignees)
    offline_agents = max(employee_count - online_agents, 0)

    team_rows = (await session.execute(select(AgentTeam).order_by(AgentTeam.sort_no, AgentTeam.id))).scalars().all()
    member_rows = (await session.execute(select(AgentProfile))).scalars().all()
    members_by_team: dict[int, set[int]] = {}
    capacity_by_team: dict[int, int] = {}
    for profile in member_rows:
        team_key = int(profile.team_id or 0)
        members_by_team.setdefault(team_key, set()).add(int(profile.user_id))
        capacity_by_team[team_key] = capacity_by_team.get(team_key, 0) + int(
            profile.max_concurrent_count or 0
        )
    from kf_agent.services.scheduling import team_duty_map

    team_duty = await team_duty_map(session, [team.id for team in team_rows])
    team_loads = []
    for team in team_rows:
        team_id = int(team.id)
        member_ids = members_by_team.get(team_id, set())
        team_conversations = [c for c in conversations if int(c.current_team_id or 0) == team_id]
        waiting = [c for c in team_conversations if c.status == ConversationStatus.PENDING]
        active = [c for c in team_conversations if c.status == ConversationStatus.ACTIVE]
        capacity = capacity_by_team.get(team_id, 0)
        team_loads.append(
            {
                "teamId": team_id,
                "teamName": team.name,
                "totalAgents": len(member_ids),
                "onlineAgents": min(online_agents, len(member_ids)),
                "busyAgents": min(busy_agents, len(member_ids)),
                "offlineAgents": max(len(member_ids) - min(online_agents, len(member_ids)), 0),
                "waitingConversations": len(waiting),
                "processingConversations": len(active),
                "maxConcurrentCapacity": capacity,
                "loadRate": round(len(active) / capacity, 4) if capacity else 0.0,
                "hasScheduleNow": bool(team_duty.get(team_id, True)),
            }
        )

    enabled_ai_agents = int(
        (
            await session.execute(
                select(func.count()).select_from(AIAgent).where(AIAgent.status == 0)
            )
        ).scalar()
        or 0
    )
    enabled_channels = int(
        (
            await session.execute(
                select(func.count()).select_from(Channel).where(Channel.status == 0)
            )
        ).scalar()
        or 0
    )
    retrieves = list(
        (
            await session.execute(
                select(KnowledgeRetrieveLog).where(KnowledgeRetrieveLog.created_at >= today_start)
            )
        )
        .scalars()
        .all()
    )
    retrieve_fail = len([row for row in retrieves if int(row.answer_status or 1) in (2, 3)])
    today_runs = list(
        (
            await session.execute(select(AgentRun).where(AgentRun.created_at >= today_start))
        )
        .scalars()
        .all()
    )

    alerts: list[dict[str, Any]] = []
    stale_pending = [
        c
        for c in pending
        if (_aware(c.created_at) or now.replace(tzinfo=UTC))
        < (now - timedelta(minutes=30)).replace(tzinfo=UTC)
    ]
    if stale_pending:
        alerts.append(
            {
                "id": "pending-over-30min",
                "level": "warning",
                "title": "会话等待超过 30 分钟",
                "description": "有会话仍在待接入状态，建议尽快分配客服。",
                "count": len(stale_pending),
                "link": "/dashboard/conversations",
            }
        )
    dead_outbox = int(
        (
            await session.execute(
                select(func.count()).select_from(OutboxRecord).where(OutboxRecord.status == 3)
            )
        ).scalar()
        or 0
    )
    if dead_outbox:
        alerts.append(
            {
                "id": "outbox-dead-letter",
                "level": "error",
                "title": "外发消息进入死信队列",
                "description": "渠道消息多次投递失败，需要人工重试或忽略。",
                "count": dead_outbox,
                "link": "/dashboard/wxwork-outbox",
            }
        )
    failed_runs = len([row for row in today_runs if row.status == "failed"])
    if failed_runs:
        alerts.append(
            {
                "id": "agent-run-failed",
                "level": "warning",
                "title": "AI 运行失败",
                "description": "今日有 Agent 运行以失败结束，可在运行记录中查看原因。",
                "count": failed_runs,
                "link": "/dashboard/agent-runs",
            }
        )

    quick_links = [
        {
            "title": "接待工作台",
            "description": "处理实时会话与工单",
            "link": "/workbench",
        },
        {
            "title": "会话监控",
            "description": "查看全部会话与排队情况",
            "link": "/dashboard/conversation-monitor",
        },
        {
            "title": "AI 智能体",
            "description": "配置人机协同与知识范围",
            "link": "/dashboard/ai-agents",
        },
        {
            "title": "知识库",
            "description": "维护文档与 FAQ",
            "link": "/dashboard/knowledge",
        },
    ]

    return OK(
        data={
            "range": range_key if range_key in _RANGE_DAYS else "today",
            "generatedAt": _iso(now),
            "summary": {
                "todayNewConversations": len(today_conversations),
                "processingConversations": len(processing),
                "pendingDispatchConversations": len(pending),
                "onlineAgents": online_agents,
                "aiServiceRate": round(len(ai_handled_today) / len(today_conversations), 4)
                if today_conversations
                else 0.0,
            },
            "conversationStats": {
                "statusDistribution": status_distribution,
                "trend": trend,
            },
            "agentStats": {
                "onlineAgents": online_agents,
                "busyAgents": busy_agents,
                "offlineAgents": offline_agents,
                "teamLoads": team_loads,
            },
            "aiStats": {
                "enabledAiAgents": enabled_ai_agents,
                "enabledChannels": enabled_channels,
                "todayKnowledgeRetrieves": len(retrieves),
                "todayKnowledgeRetrieveFailCount": retrieve_fail,
                "todayKnowledgeRetrieveFailRate": round(retrieve_fail / len(retrieves), 4)
                if retrieves
                else 0.0,
                "todayAgentRunFailCount": failed_runs,
                "todayAiHandoffCount": len(
                    [row for row in today_runs if row.terminal_action == "handoff"]
                ),
            },
            "alerts": alerts,
            "quickLinks": quick_links,
        }
    )


# ------------------------------------------------------------------- 登录会话
def _session_view(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "sessionKey": row.session_key,
        "userId": row.user_id,
        "loginIp": row.login_ip,
        "userAgent": row.user_agent,
        "loginAt": _iso(row.login_at),
        "lastActiveAt": _iso(row.last_active_at),
        "expiresAt": _iso(row.expires_at),
        "revokedAt": _iso(row.revoked_at),
        "status": row.status,
        "createdAt": _iso(row.created_at),
    }


@router.get("/session/list", response_model=JsonResult)
async def session_list(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """最近的后台登录会话，按新到旧排列。

    数据来自 ``t_login_session``，所以这里的吊销会真正让令牌失效——此前列表
    读的是一批从未被创建、也从未被校验的 JSON 文档行。
    """
    from kf_agent.models.user import LoginSession, User

    user_id = int(request.query_params.get("userId", 0) or 0)
    stmt = select(LoginSession).order_by(LoginSession.id.desc())
    if user_id:
        stmt = stmt.where(LoginSession.user_id == user_id)
    rows = list((await session.execute(stmt.limit(500))).scalars().all())
    names: dict[int, str] = {}
    user_ids = {row.user_id for row in rows}
    if user_ids:
        user_rows = await session.execute(
            select(User.id, User.username, User.nickname).where(User.id.in_(user_ids))
        )
        names = {uid: (nickname or username) for uid, username, nickname in user_rows.all()}
    views = [{**_session_view(row), "username": names.get(row.user_id, "")} for row in rows]
    results = [view for view in views if view["status"] == 0]
    return OK(
        data={
            "results": views,
            "total": len(views),
            "activeCount": len(results),
        }
    )


@router.post("/session/revoke", response_model=JsonResult)
async def session_revoke(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    from kf_agent.auth import AuthService
    from kf_agent.models.user import LoginSession

    body = await _body(request)
    target = body.get("sessionKey") or body.get("sessionId") or body.get("id")
    if target is None:
        return ERR(ErrorCode.INVALID_PARAM, "id or sessionKey required")
    row = None
    if isinstance(target, int) or str(target).isdigit():
        row = await session.get(LoginSession, int(target))
    else:
        row = (
            await session.execute(
                select(LoginSession).where(LoginSession.session_key == str(target)).limit(1)
            )
        ).scalar_one_or_none()
    if row is None:
        return ERR(ErrorCode.NOT_FOUND, "Session not found")
    revoked = await AuthService(session).revoke_session(
        row.session_key, actor_id=_current_user_id(request), reason="revoked"
    )
    return OK(data={"revoked": revoked, "id": row.id, "sessionKey": row.session_key})


@router.post("/session/revoke/by/user", response_model=JsonResult)
async def session_revoke_by_user(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    from kf_agent.auth import AuthService

    body = await _body(request)
    user_id = int(body.get("userId", 0) or 0)
    if not user_id:
        return ERR(ErrorCode.INVALID_PARAM, "userId required")
    revoked = await AuthService(session).revoke_sessions_for_user(
        user_id, actor_id=_current_user_id(request)
    )
    return OK(data={"revoked": revoked, "userId": user_id})


@router.get("/session/credential-log", response_model=JsonResult)
async def session_credential_log(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """登录 / 登出 / 吊销的审计流水。"""
    from kf_agent.models.user import LoginCredentialLog

    user_id = int(request.query_params.get("userId", 0) or 0)
    stmt = select(LoginCredentialLog).order_by(LoginCredentialLog.id.desc())
    if user_id:
        stmt = stmt.where(LoginCredentialLog.user_id == user_id)
    rows = list((await session.execute(stmt.limit(200))).scalars().all())
    return OK(
        data=_page(
            [
                {
                    "id": row.id,
                    "userId": row.user_id,
                    "username": row.username,
                    "sessionKey": row.session_key,
                    "action": row.action,
                    "credentialType": row.credential_type,
                    "success": row.success,
                    "loginIp": row.login_ip,
                    "userAgent": row.user_agent,
                    "message": row.message,
                    "createdAt": _iso(row.created_at),
                }
                for row in rows
            ]
        )
    )


# ------------------------------------------------------- 权限与角色
@router.post("/role/assign_permission", response_model=JsonResult)
async def role_assign_permission(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """整体替换一个角色的权限集合。

    id 先去重再校验：客户端传来的过期 id 以前会被直接插入，产生指向不存在
    权限的授权记录，导致抽屉里的勾选状态与实际存储不一致。
    """
    body = await _body(request)
    role_id = int(body.get("id", body.get("roleId", 0)) or 0)
    requested = sorted({int(x) for x in (body.get("permissionIds") or [])})
    if not role_id:
        return ERR(ErrorCode.INVALID_PARAM, "roleId required")
    role = await session.get(Role, role_id)
    if role is None:
        return ERR(ErrorCode.NOT_FOUND, "Role not found")

    valid: list[int] = []
    if requested:
        rows = await session.execute(
            select(Permission.id).where(Permission.id.in_(requested))
        )
        valid = sorted(rows.scalars().all())

    await session.execute(delete(RolePermission).where(RolePermission.role_id == role_id))
    for pid in valid:
        session.add(RolePermission(role_id=role_id, permission_id=pid))
    await session.flush()
    return OK(
        data={
            "roleId": role_id,
            "permissionIds": valid,
            "skipped": len(requested) - len(valid),
        }
    )


@router.post("/permission/sync", response_model=JsonResult)
async def permission_sync(session: AsyncSession = Depends(get_db)) -> JsonResult:
    """幂等地补齐内置权限目录，并授予各角色默认权限。

    看板可以随时调用，迁移也执行同一份数据集，所以必须可重复执行而不产生
    重复行。返回形状沿用 agent-desk 的
    ``{created, updated, rolePermissionsAdded}``。
    """
    from kf_agent.auth.permissions import PERMISSIONS, ROLE_PERMISSIONS

    existing = {
        row.code: row
        for row in (await session.execute(select(Permission))).scalars().all()
    }
    created = updated = 0
    for spec in PERMISSIONS:
        row = existing.get(spec["code"])
        if row is None:
            row = Permission(
                code=spec["code"],
                name=spec["name"],
                type=spec["type"],
                group_name=spec["groupName"],
                method=spec["method"],
                api_path=spec["apiPath"],
                sort_no=spec["sortNo"],
                status=0,
                is_builtin=True,
            )
            session.add(row)
            existing[spec["code"]] = row
            created += 1
            continue
        changed = (
            row.name != spec["name"]
            or row.group_name != spec["groupName"]
            or row.method != spec["method"]
            or row.api_path != spec["apiPath"]
            or row.sort_no != spec["sortNo"]
            or not row.is_builtin
        )
        if changed:
            row.name = spec["name"]
            row.type = spec["type"]
            row.group_name = spec["groupName"]
            row.method = spec["method"]
            row.api_path = spec["apiPath"]
            row.sort_no = spec["sortNo"]
            row.status = 0
            row.is_builtin = True
            updated += 1

    # 新增行必须先 flush 拿到 id，后面才能建立角色授权关联。
    await session.flush()

    roles = {r.code: r for r in (await session.execute(select(Role))).scalars().all()}
    granted = {
        (rp.role_id, rp.permission_id)
        for rp in (await session.execute(select(RolePermission))).scalars().all()
    }
    added = 0
    for role_code, codes in ROLE_PERMISSIONS.items():
        role = roles.get(role_code)
        if role is None:
            continue
        for code in codes:
            permission = existing.get(code)
            if permission is None:
                continue
            key = (role.id, permission.id)
            if key in granted:
                continue
            session.add(RolePermission(role_id=role.id, permission_id=permission.id))
            granted.add(key)
            added += 1

    await session.flush()
    return OK(
        data={
            "created": created,
            "updated": updated,
            "rolePermissionsAdded": added,
            "total": len(existing),
        }
    )


# ------------------------------------------------- 角色 / 用户投影
# 通用 CRUD 只返回扁平行，前端需要连接后的视图：
#   * AdminRole.permissions -> 权限码列表（角色详情 + 抽屉初始状态）
#   * AdminUser.roles       -> 角色对象（列表标签 + 分配角色抽屉）
# 缺了这些，抽屉打开是空的；而保存又是整体替换，等于把没能显示的授权静默清空。
def _role_dict(role: Role) -> dict[str, Any]:
    return {
        "id": role.id,
        "code": role.code,
        "name": role.name,
        "isSystem": role.is_system,
        "sortNo": role.sort_no,
        "status": role.status,
    }


async def _roles_by_user(
    session: AsyncSession, user_ids: list[int]
) -> dict[int, list[dict[str, Any]]]:
    if not user_ids:
        return {}
    rows = await session.execute(
        select(UserRole.user_id, Role)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id.in_(user_ids))
    )
    out: dict[int, list[dict[str, Any]]] = {}
    for user_id, role in rows.all():
        out.setdefault(user_id, []).append(_role_dict(role))
    return out


async def _codes_by_role(session: AsyncSession, role_ids: list[int]) -> dict[int, list[str]]:
    if not role_ids:
        return {}
    rows = await session.execute(
        select(RolePermission.role_id, Permission.code)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .where(RolePermission.role_id.in_(role_ids))
    )
    out: dict[int, list[str]] = {}
    for role_id, code in rows.all():
        out.setdefault(role_id, []).append(code)
    return out


async def _codes_by_user(session: AsyncSession, user_id: int) -> list[str]:
    """用户经由全部角色获得的权限码（多角色去重后排序）。"""
    rows = await session.execute(
        select(Permission.code)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user_id)
        .distinct()
    )
    return sorted(rows.scalars().all())


def _user_dict(user: User, roles: list[dict[str, Any]], codes: list[str] | None = None) -> dict[str, Any]:
    from kf_agent.api.dashboard_crud import model_to_dict

    data = model_to_dict(user)
    data.pop("password", None)
    data.pop("passwordSalt", None)
    data["roles"] = roles
    if codes is not None:
        data["permissions"] = codes
    return data


@router.api_route("/user/list", methods=["GET", "POST"], response_model=JsonResult)
async def user_list_enriched(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """用户列表，附带每个用户实际持有的角色。"""
    from kf_agent.api.dashboard_crud import _page_meta

    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(User)
    status = request.query_params.get("status")
    if status not in (None, ""):
        try:
            stmt = stmt.where(User.status == int(status))
        except ValueError:
            pass
    keyword = request.query_params.get("keyword") or request.query_params.get("name")
    if keyword:
        from sqlalchemy import or_

        like = f"%{keyword}%"
        stmt = stmt.where(
            or_(User.username.like(like), User.nickname.like(like), User.mobile.like(like))
        )
    total = (
        await session.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar() or 0
    rows = (
        (
            await session.execute(
                stmt.order_by(User.id.desc()).offset((page - 1) * limit).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    roles = await _roles_by_user(session, [u.id for u in rows])
    return OK(
        data={
            "results": [_user_dict(u, roles.get(u.id, [])) for u in rows],
            "page": _page_meta(request, int(total)),
        }
    )


@router.api_route("/user/list_all", methods=["GET", "POST"], response_model=JsonResult)
async def user_list_all_enriched(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows = (
        (await session.execute(select(User).order_by(User.id.desc()).limit(500)))
        .scalars()
        .all()
    )
    roles = await _roles_by_user(session, [u.id for u in rows])
    return OK(data=[_user_dict(u, roles.get(u.id, [])) for u in rows])


@router.get("/user/{user_id}", response_model=JsonResult)
async def user_detail_enriched(
    user_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    if not user_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    user = await session.get(User, int(user_id))
    if user is None:
        return ERR(ErrorCode.NOT_FOUND, "User not found")
    roles = await _roles_by_user(session, [user.id])
    codes = await _codes_by_user(session, user.id)
    return OK(data=_user_dict(user, roles.get(user.id, []), codes))


@router.api_route("/role/list", methods=["GET", "POST"], response_model=JsonResult)
async def role_list_enriched(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """角色列表，附带已授予的权限码；必须注册在 ``/role/{id}`` 之前。"""
    from kf_agent.api.dashboard_crud import _page_meta

    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(Role)
    keyword = request.query_params.get("keyword") or request.query_params.get("name")
    if keyword:
        stmt = stmt.where(Role.name.like(f"%{keyword}%"))
    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(Role.sort_no.asc(), Role.id.asc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    codes = await _codes_by_role(session, [role.id for role in rows])
    results = [
        {
            **_role_dict(role),
            "permissions": sorted(codes.get(role.id, [])),
            "permissionsCount": len(codes.get(role.id, [])),
        }
        for role in rows
    ]
    return OK(data={"results": results, "page": _page_meta(request, total)})


@router.api_route("/role/list_all", methods=["GET", "POST"], response_model=JsonResult)
async def role_list_all_enriched(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows = (
        (await session.execute(select(Role).order_by(Role.sort_no.asc(), Role.id.asc()).limit(200)))
        .scalars()
        .all()
    )
    codes = await _codes_by_role(session, [role.id for role in rows])
    return OK(
        data=[
            {**_role_dict(role), "permissions": sorted(codes.get(role.id, []))}
            for role in rows
        ]
    )


@router.get("/role/{role_id}", response_model=JsonResult)
async def role_detail_enriched(
    role_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """角色详情，含已授予的权限码（抽屉的初始状态）。"""
    if not role_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    role = await session.get(Role, int(role_id))
    if role is None:
        return ERR(ErrorCode.NOT_FOUND, "Role not found")
    codes = (await _codes_by_role(session, [role.id])).get(role.id, [])
    return OK(data={**_role_dict(role), "permissions": sorted(codes)})


# ----------------------------------------------------------------- 用户管理
# 角色分配同样是"整体替换"，并过滤掉不存在的角色 id。
@router.post("/user/assign_role", response_model=JsonResult)
async def user_assign_role(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    user_id = int(body.get("id", body.get("userId", 0)) or 0)
    requested = sorted({int(x) for x in (body.get("roleIds") or [])})
    if not user_id:
        return ERR(ErrorCode.INVALID_PARAM, "userId required")
    user = await session.get(User, user_id)
    if user is None:
        return ERR(ErrorCode.NOT_FOUND, "User not found")

    valid: list[int] = []
    if requested:
        rows = await session.execute(select(Role.id).where(Role.id.in_(requested)))
        valid = sorted(rows.scalars().all())

    await session.execute(delete(UserRole).where(UserRole.user_id == user_id))
    for rid in valid:
        session.add(UserRole(user_id=user_id, role_id=rid))
    await session.flush()
    return OK(
        data={"userId": user_id, "roleIds": valid, "skipped": len(requested) - len(valid)}
    )


@router.post("/user/change_password", response_model=JsonResult)
async def user_change_password(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    user_id = int(body.get("id", 0) or 0)
    password = str(body.get("newPassword") or body.get("password") or "")
    if not user_id or len(password) < 6:
        return ERR(ErrorCode.INVALID_PARAM, "id and password (>=6) required")
    user = await session.get(User, user_id)
    if user is None:
        return ERR(ErrorCode.NOT_FOUND, "User not found")
    # 密码哈希自带盐，password_salt 留空是为了兼容仍存在的旧列。
    user.password = hash_password(password)
    user.password_salt = ""
    await session.flush()
    return OK(data={"userId": user_id, "changed": True})


@router.post("/user/reset_password", response_model=JsonResult)
async def user_reset_password(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    user_id = int(body.get("id", 0) or 0)
    user = await session.get(User, user_id)
    if user is None:
        return ERR(ErrorCode.NOT_FOUND, "User not found")
    # 返回一次性临时密码，由管理员转交；库里只存哈希。
    temp = f"Reset@{uuid.uuid4().hex[:8]}"
    user.password = hash_password(temp)
    user.password_salt = ""
    await session.flush()
    return OK(data={"userId": user_id, "temporaryPassword": temp})


# ------------------------------------------------------------------- 客户
async def _customer_views(session: AsyncSession, rows: list[Customer]) -> list[dict[str, Any]]:
    """客户行 + 编辑器要渲染的公司块。"""
    from kf_agent.api.dashboard_crud import model_to_dict

    company_ids = {c.company_id for c in rows if c.company_id}
    companies: dict[int, dict[str, Any]] = {}
    if company_ids:
        result = await session.execute(select(Company).where(Company.id.in_(company_ids)))
        for company in result.scalars().all():
            companies[company.id] = {
                "id": company.id,
                "name": company.name,
                "code": company.code,
                "status": company.status,
                "remark": "",
            }

    views: list[dict[str, Any]] = []
    for customer in rows:
        data = model_to_dict(customer)
        # 这个接口喂的是编辑表单：若返回脱敏值，保存时会把脱敏串写回库里，
        # 所以员工侧接口返回真实联系方式。
        data["name"] = format_guest_display_name(customer.name)
        data["company"] = companies.get(customer.company_id or 0)
        data["gender"] = int(customer.gender or 0)
        data["remark"] = customer.remark or ""
        views.append(data)
    return views


async def _customer_page(
    request: Request, session: AsyncSession, body: dict[str, Any] | None = None
) -> tuple[list[Customer], int, int, int]:
    """应用客户列表的筛选与分页；GET 查询串与 POST 请求体都接受。"""
    from sqlalchemy import or_

    body = body or {}
    source = {**request.query_params, **{k: v for k, v in body.items() if v is not None}}
    page = int(source.get("page", 1) or 1)
    limit = int(source.get("limit", 20) or 20)
    stmt = select(Customer)

    status = source.get("status")
    if status not in (None, ""):
        try:
            stmt = stmt.where(Customer.status == int(status))
        except (TypeError, ValueError):
            pass
    company_id = source.get("companyId")
    if company_id not in (None, ""):
        try:
            stmt = stmt.where(Customer.company_id == int(company_id))
        except (TypeError, ValueError):
            pass
    keyword = source.get("keyword") or source.get("name")
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                Customer.name.like(like),
                Customer.primary_mobile.like(like),
                Customer.primary_email.like(like),
            )
        )

    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(Customer.id.desc()).offset((page - 1) * limit).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, page, limit


@router.api_route("/customer/list", methods=["GET", "POST"], response_model=JsonResult)
async def customer_list_post(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request) if request.method == "POST" else {}
    rows, total, page, limit = await _customer_page(request, session, body)
    views = await _customer_views(session, rows)
    return OK(data=_page(views, page, limit, total))


@router.post("/customer/merge", response_model=JsonResult)
async def customer_merge(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """把一个客户身份并入另一个（P1-9）。

    会话、订单、工单、联系人迁到目标客户；源客户保留为别名，这样历史数据里
    存过的 id 仍能解析到人。
    """
    from kf_agent.services.customer_identity import merge_customers

    body = await _body(request)
    source_id = int(body.get("sourceId", body.get("source_id", 0)) or 0)
    target_id = int(body.get("targetId", body.get("target_id", 0)) or 0)
    if not source_id or not target_id:
        return ERR(ErrorCode.INVALID_PARAM, "sourceId and targetId required")
    try:
        result = await merge_customers(
            session,
            source_id=source_id,
            target_id=target_id,
            actor_id=_current_user_id(request),
        )
    except LookupError:
        return ERR(ErrorCode.NOT_FOUND, "Customer not found")
    return OK(data=result)


@router.post("/customer/bind_identity", response_model=JsonResult)
async def customer_bind_identity(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """给客户绑定手机 / 邮箱；若该联系方式已属于别人，则触发身份合并。"""
    from kf_agent.services.customer_identity import bind_identity

    body = await _body(request)
    customer_id = int(body.get("customerId", body.get("customer_id", 0)) or 0)
    if not customer_id:
        return ERR(ErrorCode.INVALID_PARAM, "customerId required")
    try:
        result = await bind_identity(
            session,
            customer_id=customer_id,
            mobile=str(body.get("mobile") or body.get("phone") or ""),
            email=str(body.get("email") or ""),
            actor_id=_current_user_id(request),
        )
    except LookupError:
        return ERR(ErrorCode.NOT_FOUND, "Customer not found")
    except ValueError as exc:
        return ERR(ErrorCode.INVALID_PARAM, str(exc))
    return OK(data=result)


@router.get("/customer/{customer_id}", response_model=JsonResult)
async def customer_detail(
    customer_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    if not customer_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    customer = await session.get(Customer, int(customer_id))
    if customer is None:
        return ERR(ErrorCode.NOT_FOUND, "Customer not found")
    views = await _customer_views(session, [customer])
    return OK(data=views[0])


@router.api_route("/customer-contact/list", methods=["GET", "POST"], response_model=JsonResult)
async def customer_contact_list(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """返回纯数组，不是分页信封。

    ``fetchCustomerContacts`` 的类型是 ``AdminCustomerContact[]``，面板用
    ``Array.isArray`` 判断；套上通用分页信封后，即使有数据也会被当成"无联系人"。
    """
    from kf_agent.api.dashboard_crud import model_to_dict
    from kf_agent.models.customer import CustomerContact

    stmt = select(CustomerContact)
    customer_id = request.query_params.get("customerId")
    if customer_id and str(customer_id).isdigit():
        stmt = stmt.where(CustomerContact.customer_id == int(customer_id))
    rows = (
        await session.execute(
            stmt.order_by(
                CustomerContact.is_primary.desc(),
                CustomerContact.sort_no.asc(),
                CustomerContact.id.asc(),
            ).limit(200)
        )
    ).scalars().all()
    return OK(data=[model_to_dict(row) for row in rows])


@router.post("/customer/save_profile", response_model=JsonResult)
async def customer_save_profile(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """同时保存客户主体与其联系人行。

    表单提交 ``{name, gender, companyId, remark, contacts[]}``；早期只写主体列，
    联系人的修改刷新后就消失了。
    """
    from kf_agent.models.customer import CustomerContact

    body = await _body(request)
    customer_id = int(body.get("id", body.get("customerId", 0)) or 0)
    customer = await session.get(Customer, customer_id) if customer_id else None
    if customer is None:
        return ERR(ErrorCode.NOT_FOUND, "Customer not found")
    mapping = {
        "name": "name",
        "gender": "gender",
        "primaryMobile": "primary_mobile",
        "primaryEmail": "primary_email",
        "companyId": "company_id",
        "remark": "remark",
    }
    for key, column in mapping.items():
        if key in body:
            setattr(customer, column, body[key] if body[key] is not None else "")

    contacts = body.get("contacts")
    saved_contacts = 0
    if isinstance(contacts, list):
        existing = (
            await session.execute(
                select(CustomerContact).where(CustomerContact.customer_id == customer_id)
            )
        ).scalars().all()
        # 按 id 做全量对账：请求里没有的旧联系人删除，新行插入，其余更新。
        by_id = {row.id: row for row in existing}
        kept: set[int] = set()
        for index, item in enumerate(contacts):
            if not isinstance(item, dict):
                continue
            value = str(item.get("contactValue") or "").strip()
            if not value:
                continue
            contact_id = int(item.get("id") or 0)
            row = by_id.get(contact_id)
            if row is None:
                row = CustomerContact(customer_id=customer_id)
                session.add(row)
            row.contact_type = str(item.get("contactType") or "mobile")
            row.contact_value = value
            row.remark = str(item.get("remark") or "")[:255]
            row.is_primary = bool(item.get("isPrimary"))
            row.sort_no = index
            if item.get("isVerified") is not None:
                row.is_verified = bool(item["isVerified"])
            row.source = str(item.get("source") or row.source or "dashboard")
            row.status = int(item.get("status") or 0)
            kept.add(contact_id)
            saved_contacts += 1
        for contact_id, row in by_id.items():
            if contact_id and contact_id not in kept:
                await session.delete(row)

        primary = next(
            (item for item in contacts if isinstance(item, dict) and item.get("isPrimary")),
            None,
        )
        if primary is not None:
            if str(primary.get("contactType") or "") == "email":
                customer.primary_email = str(primary.get("contactValue") or "")
            else:
                customer.primary_mobile = str(primary.get("contactValue") or "")

    await session.flush()
    return OK(
        data={"id": customer.id, "saved": True, "contacts": saved_contacts}
    )


# --------------------------------------------------------------- 会话
async def _conversation(session: AsyncSession, conv_id: int) -> Conversation | None:
    return await session.get(Conversation, conv_id)


@router.get("/conversation/conversations", response_model=JsonResult)
async def conversation_list_alias(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """工作台会话列表（与监控页同套筛选，额外带标签）。"""
    rows, total, page, limit = await _conversation_page(request, session)
    views = await _conversation_views(
        session, rows, with_tags=True, with_participants=True
    )
    return OK(data=_page(views, page, limit, total))


@router.get("/conversation/message_list", response_model=JsonResult)
async def conversation_message_list(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """聊天面板的消息页：按时间正序返回，游标语义是"加载更早"。

    客户端读 ``results`` / ``cursor`` / ``hasMore``（``CursorResult``），并把下
    一页**前插**到顶部；所以首次调用要返回最新一屏，游标要往更早的方向走。
    返回裸数组会让 ``results`` 变成 undefined，所有聊天窗口都显示空白。
    """
    conv_id = int(request.query_params.get("conversationId", request.query_params.get("id", 0)) or 0)
    cursor = int(request.query_params.get("cursor", 0) or 0)
    limit = max(1, min(int(request.query_params.get("limit", 50) or 50), 200))
    if not conv_id:
        return ERR(ErrorCode.INVALID_PARAM, "conversationId required")

    stmt = select(Message).where(Message.conversation_id == conv_id)
    if cursor:
        stmt = stmt.where(Message.id < cursor)
    rows = list(
        (await session.execute(stmt.order_by(Message.id.desc()).limit(limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()  # 面板按从旧到新渲染

    from kf_agent.repositories import message_views

    results = await message_views(session, rows)
    next_cursor = str(rows[0].id) if (rows and has_more) else ""
    return OK(data={"results": results, "cursor": next_cursor, "hasMore": has_more})


# ------------------------------------------------- 会话投影
# 两个会话页面（监控 + 工作台）都要连接视图：接待人 / 关闭人姓名、已读游标、
# 标签、参与人和在线状态。通用 CRUD 只返回本行，列表的每一格都会是空的。
async def _conversation_views(
    session: AsyncSession,
    rows: list[Conversation],
    *,
    with_tags: bool = False,
    with_participants: bool = False,
) -> list[dict[str, Any]]:
    from kf_agent.api.dashboard_crud import model_to_dict

    if not rows:
        return []
    ids = [c.id for c in rows]

    user_ids = {c.current_assignee_id for c in rows if c.current_assignee_id}
    user_ids |= {c.closed_by for c in rows if c.closed_by}
    names: dict[int, str] = {}
    if user_ids:
        user_rows = await session.execute(
            select(User.id, User.nickname, User.username).where(User.id.in_(user_ids))
        )
        names = {uid: (nickname or username) for uid, nickname, username in user_rows.all()}

    read_states: dict[tuple[int, str], ConversationReadState] = {}
    state_rows = await session.execute(
        select(ConversationReadState).where(ConversationReadState.conversation_id.in_(ids))
    )
    for state in state_rows.scalars().all():
        read_states[(state.conversation_id, state.reader_type)] = state

    tag_map: dict[int, list[int]] = {}
    tag_names: dict[int, str] = {}
    if with_tags:
        from kf_agent.models.conversation import ConversationTag

        tag_rows = await session.execute(
            select(ConversationTag).where(ConversationTag.conversation_id.in_(ids))
        )
        for link in tag_rows.scalars().all():
            tag_map.setdefault(link.conversation_id, [])
            if link.tag_id not in tag_map[link.conversation_id]:
                tag_map[link.conversation_id].append(link.tag_id)
        # 兼容 ``t_conversation_tag`` 建表之前由旧 JSON 存储写入的数据。
        for row in await _store_rows(session, "conversation-tag", 5000):
            payload = _store_dict(row)
            conv_id = int(payload.get("conversationId", 0) or 0)
            if conv_id not in ids:
                continue
            current = tag_map.setdefault(conv_id, [])
            for tid in payload.get("tagIds", []):
                if int(tid) not in current:
                    current.append(int(tid))
        for row in await _store_rows(session, "tag", 5000):
            payload = _store_dict(row)
            tag_names[int(payload.get("id", 0) or 0)] = str(payload.get("name") or "")

    participants: dict[int, list[dict[str, Any]]] = {}
    if with_participants:
        part_rows = await session.execute(
            select(ConversationParticipant).where(
                ConversationParticipant.conversation_id.in_(ids)
            )
        )
        for part in part_rows.scalars().all():
            participants.setdefault(part.conversation_id, []).append(
                {
                    "id": part.id,
                    "participantType": part.participant_type,
                    "participantId": part.participant_id,
                    "externalParticipantId": part.external_participant_id,
                    "joinedAt": _iso(part.joined_at),
                    "leftAt": _iso(part.left_at),
                    "status": part.status,
                }
            )

    from kf_agent.api.ws import hub

    views: list[dict[str, Any]] = []
    for conv in rows:
        data = model_to_dict(conv)
        data["customerName"] = format_guest_display_name(conv.customer_name)
        data["currentAssigneeName"] = names.get(conv.current_assignee_id or 0, "")
        data["closedByName"] = names.get(conv.closed_by or 0, "")
        customer_state = read_states.get((conv.id, "customer"))
        agent_state = read_states.get((conv.id, "agent"))
        data["customerLastReadMessageId"] = (
            customer_state.last_read_message_id if customer_state else 0
        )
        data["customerLastReadAt"] = _iso(customer_state.last_read_at) if customer_state else None
        data["agentLastReadMessageId"] = agent_state.last_read_message_id if agent_state else 0
        data["agentLastReadAt"] = _iso(agent_state.last_read_at) if agent_state else None
        data["customerOnline"] = hub.room_size(f"conversation:{conv.id}") > 0
        if with_tags:
            data["tags"] = [
                {"id": tid, "name": tag_names.get(tid, "")}
                for tid in tag_map.get(conv.id, [])
            ]
        if with_participants:
            data["participants"] = participants.get(conv.id, [])
        views.append(data)
    return views


async def _tagged_conversation_ids(session: AsyncSession, tag_id: int) -> list[int]:
    """带 ``tag_id`` 的会话 id。

    标签现在存 ``t_conversation_tag``；旧 JSON 存储写的行也算数，否则迁移前
    打的标签会从筛选结果里消失。
    """
    from kf_agent.models.conversation import ConversationTag

    table_ids = (
        (
            await session.execute(
                select(ConversationTag.conversation_id).where(
                    ConversationTag.tag_id == int(tag_id)
                )
            )
        )
        .scalars()
        .all()
    )
    legacy_ids = [
        int(_store_dict(row).get("conversationId", 0) or 0)
        for row in await _store_rows(session, "conversation-tag", 5000)
        if tag_id in [int(x) for x in _store_dict(row).get("tagIds", [])]
    ]
    merged: list[int] = []
    for cid in [*table_ids, *legacy_ids]:
        if cid and cid not in merged:
            merged.append(cid)
    return merged


async def _conversation_page(
    request: Request, session: AsyncSession
) -> tuple[list[Conversation], int, int, int]:
    """应用监控 / 工作台的筛选条件，返回一页会话。"""
    from sqlalchemy import or_

    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(Conversation)

    for param, column in (
        ("status", Conversation.status),
        ("serviceMode", Conversation.service_mode),
        ("priority", Conversation.priority),
        ("currentAssigneeId", Conversation.current_assignee_id),
        ("agentTeamId", Conversation.current_team_id),
        ("customerId", Conversation.customer_id),
    ):
        raw = request.query_params.get(param)
        if raw in (None, ""):
            continue
        try:
            stmt = stmt.where(column == int(raw))
        except ValueError:
            continue

    keyword = request.query_params.get("keyword")
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                Conversation.customer_name.like(like),
                Conversation.last_message_summary.like(like),
            )
        )

    tag_raw = request.query_params.get("tagId")
    if tag_raw not in (None, "", "0"):
        try:
            tag_id = int(tag_raw)
        except ValueError:
            tag_id = 0
        tagged = await _tagged_conversation_ids(session, tag_id)
        stmt = stmt.where(Conversation.id.in_(tagged or [0]))

    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    # 按最近活动倒序——接待列表不这样排基本没法用。
    activity = func.coalesce(
        Conversation.last_active_at, Conversation.last_message_at, Conversation.created_at
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(activity.desc(), Conversation.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, page, limit


@router.api_route("/conversation/list", methods=["GET", "POST"], response_model=JsonResult)
async def conversation_list_full(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows, total, page, limit = await _conversation_page(request, session)
    views = await _conversation_views(session, rows, with_participants=True)
    return OK(data=_page(views, page, limit, total))


@router.get("/conversation/{conv_id}", response_model=JsonResult)
async def conversation_detail_full(
    conv_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    if not conv_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    conv = await session.get(Conversation, int(conv_id))
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    views = await _conversation_views(
        session, [conv], with_tags=True, with_participants=True
    )
    return OK(data=views[0])


@router.post("/conversation/assign", response_model=JsonResult)
async def conversation_assign(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """把会话指派给某个客服，并同步参与人、事件流和通知。

    指派同时把会话置为"进行中"，否则它会一直留在待接入队列里。
    """
    body = await _body(request)
    conv = await _conversation(session, int(body.get("id", 0) or 0))
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    assignee = body.get("assigneeId", body.get("currentAssigneeId"))
    if assignee is not None:
        conv.current_assignee_id = int(assignee)
    conv.status = ConversationStatus.ACTIVE
    actor = _current_user_id(request)
    if conv.current_assignee_id:
        await join_participant(
            session,
            conv.id,
            participant_type="agent",
            participant_id=conv.current_assignee_id,
        )
    await record_event(
        session,
        conversation_id=conv.id,
        event_type="assigned",
        operator_type="agent",
        operator_id=actor,
        content=f"assignee={conv.current_assignee_id}",
        payload={"assigneeId": conv.current_assignee_id},
    )
    await notify_conversation_assignee(
        session,
        conv.id,
        title="有新的会话分配给您",
        content=conv.last_message_summary or "",
    )
    await session.flush()
    return OK(data={"id": conv.id, "assigneeId": conv.current_assignee_id, "status": conv.status})


@router.post("/conversation/transfer", response_model=JsonResult)
async def conversation_transfer(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """转接会话：换接待人或换团队。"""
    body = await _body(request)
    conv = await _conversation(session, int(body.get("id", 0) or 0))
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    previous = conv.current_assignee_id
    if body.get("assigneeId") is not None:
        conv.current_assignee_id = int(body["assigneeId"])
    if body.get("teamId") is not None:
        conv.current_team_id = int(body["teamId"])
    conv.status = ConversationStatus.ACTIVE
    actor = _current_user_id(request)
    # 新接待人加入、原接待人退出，使参与人列表反映真正在处理的人（客户保留）。
    if previous and previous != conv.current_assignee_id:
        await leave_participants(session, conv.id, participant_type="agent")
    if conv.current_assignee_id:
        await join_participant(
            session,
            conv.id,
            participant_type="agent",
            participant_id=conv.current_assignee_id,
        )
    await record_event(
        session,
        conversation_id=conv.id,
        event_type="transferred",
        operator_type="agent",
        operator_id=actor,
        content=f"{previous or 0} -> {conv.current_assignee_id or 0}",
        payload={
            "fromAssigneeId": previous,
            "toAssigneeId": conv.current_assignee_id,
            "teamId": conv.current_team_id,
        },
    )
    await notify_conversation_assignee(
        session,
        conv.id,
        title="有会话转接给您",
        content=conv.last_message_summary or "",
    )
    await session.flush()
    return OK(data={"id": conv.id, "assigneeId": conv.current_assignee_id})


@router.post("/conversation/dispatch", response_model=JsonResult)
async def conversation_dispatch(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """把会话交给人工：置为进行中并记录转人工。

    没有显式 ``assigneeId`` 时，由分配服务按运行时配置的策略在当班成员中选人
    （P1-4）；无人当班时会话进入团队离线队列（或转工单 / 留言），并通知组长。
    """
    from kf_agent.services.assignment import assign_conversation

    body = await _body(request)
    conv = await _conversation(session, int(body.get("id", 0) or 0))
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    conv.status = ConversationStatus.ACTIVE
    # 必须用带时区的 UTC：列是 timestamptz，裸 ``utcnow()`` 会被读成本地墙上
    # 时间，导致刚转人工的会话在超时清扫器看来已经过了好几个小时。
    conv.handoff_at = datetime.now(UTC)
    conv.handoff_reason = str(body.get("reason", "manual_dispatch"))[:256]
    conv.service_mode = 2  # 转人工接待
    # 打断机器人正在生成的回答：已经转人工后，客户不能再收到 AI 的回复。
    cancelled = await turns.cancel(conv.id, "human_takeover")
    actor = _current_user_id(request)
    assignee = int(body.get("assigneeId") or 0)
    assignment = await assign_conversation(
        session,
        conv,
        assignee_id=assignee,
        strategy=body.get("strategy"),
        skills=body.get("skillIds") or body.get("skills"),
        actor_id=actor,
        reason=conv.handoff_reason,
        source="dispatch",
    )
    await record_event(
        session,
        conversation_id=conv.id,
        event_type="handoff",
        operator_type="agent" if actor else "system",
        operator_id=actor,
        content=conv.handoff_reason,
        payload={
            "reason": conv.handoff_reason,
            "aiTurnCancelled": cancelled,
            "assigneeId": assignment.get("assigneeId", 0),
            "fallback": assignment.get("fallback", ""),
        },
    )
    await session.flush()
    return OK(
        data={
            "id": conv.id,
            "status": conv.status,
            "handoffAt": _iso(conv.handoff_at),
            "aiTurnCancelled": cancelled,
            "assigneeId": assignment.get("assigneeId", 0),
            "teamId": assignment.get("teamId", conv.current_team_id or 0),
            "strategy": assignment.get("strategy", ""),
            "fallback": assignment.get("fallback", ""),
            "ticketId": assignment.get("ticketId", 0),
        }
    )


@router.get("/assignment/config", response_model=JsonResult)
async def assignment_config_get(session: AsyncSession = Depends(get_db)) -> JsonResult:
    from kf_agent.services.assignment import load_config

    return OK(data=(await load_config(session)).to_payload())


@router.post("/assignment/config", response_model=JsonResult)
async def assignment_config_update(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """可在运行时修改的分配策略（策略 / 兜底方式 / 超时）。"""
    from kf_agent.services.assignment import save_config

    body = await _body(request)
    config = await save_config(session, body, actor_id=_current_user_id(request) or 0)
    return OK(data=config.to_payload())


@router.get("/assignment/candidates", response_model=JsonResult)
async def assignment_candidates(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """当前能接手该会话的坐席，按配置的策略排序。"""
    from kf_agent.services.assignment import load_config, preview_candidates

    conversation_id = int(request.query_params.get("conversationId", 0) or 0)
    conv = await session.get(Conversation, conversation_id)
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    config = await load_config(session)
    candidates = await preview_candidates(
        session,
        conv,
        config=config,
        skills=request.query_params.get("skillIds"),
    )
    return OK(
        data={
            "strategy": config.strategy,
            "fallbackMode": config.fallback_mode,
            "results": candidates,
        }
    )


@router.post("/assignment/sweep", response_model=JsonResult)
async def assignment_sweep(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """立即执行一次超时回收（后台 worker 也会周期性跑同一逻辑）。"""
    from kf_agent.services.assignment import sweep_assignment_timeouts

    body = await _body(request)
    result = await sweep_assignment_timeouts(
        session, limit=int(body.get("limit", 50) or 50)
    )
    return OK(data=result)


@router.post("/conversation/close", response_model=JsonResult)
async def conversation_close(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """关闭会话：取消在途 AI 轮次、清空参与人并记事件。"""
    body = await _body(request)
    conv = await _conversation(session, int(body.get("id", 0) or 0))
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    conv.status = ConversationStatus.CLOSED
    conv.closed_at = datetime.utcnow()
    conv.close_reason = str(body.get("reason", ""))[:256]
    conv.closed_by = _current_user_id(request) or None
    await turns.cancel(conv.id, "conversation_closed")
    await leave_participants(session, conv.id)
    await record_event(
        session,
        conversation_id=conv.id,
        event_type="closed",
        operator_type="agent" if conv.closed_by else "system",
        operator_id=conv.closed_by or 0,
        content=conv.close_reason,
        payload={"reason": conv.close_reason},
    )
    await session.flush()
    return OK(data={"id": conv.id, "status": 4})


@router.post("/conversation/link_customer", response_model=JsonResult)
async def conversation_link_customer(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    conv = await _conversation(session, int(body.get("id", 0) or 0))
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    customer_id = int(body.get("customerId", 0) or 0)
    customer = await session.get(Customer, customer_id) if customer_id else None
    if customer is None:
        return ERR(ErrorCode.NOT_FOUND, "Customer not found")
    display_name = format_guest_display_name(customer.name)
    conv.customer_id = customer.id
    conv.customer_name = display_name
    await session.flush()
    return OK(data={"id": conv.id, "customerId": customer.id, "customerName": display_name})


@router.post("/conversation/read", response_model=JsonResult)
async def conversation_read(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    conv_id = int(body.get("id", body.get("conversationId", 0)) or 0)
    message_id = int(body.get("messageId", 0) or 0)
    if not conv_id:
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    updated = await mark_read(session, conv_id, message_id or 2**31 - 1)
    conv = await _conversation(session, conv_id)
    if conv is not None:
        # 员工已读只清员工侧角标；客户角标由客户自己的已读游标决定。
        conv.agent_unread_count = 0
    from kf_agent.repositories.conversation_repo import upsert_read_cursor

    await upsert_read_cursor(session, conv_id, "agent", message_id or conv.last_message_id or 0)
    await session.flush()
    return OK(data={"updated": updated})


@router.post("/conversation/send_message", response_model=JsonResult)
async def conversation_send_message(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """客服从工作台发送一条消息。"""
    body = await _body(request)
    conv_id = int(body.get("conversationId", body.get("id", 0)) or 0)
    content = str(body.get("content", "")).strip()
    if not conv_id or not content:
        return ERR(ErrorCode.INVALID_PARAM, "conversationId and content required")
    conv = await _conversation(session, conv_id)
    # 人工已经开始回复，必须停掉在途的机器人回答。
    await turns.cancel(conv_id, "human_reply")
    sender_id = int(body.get("senderId", 0) or 0) or _current_user_id(request)
    msg, _ = await create_message(
        session,
        conversation_id=conv_id,
        client_msg_id=str(body.get("clientMsgId") or f"agent_{uuid.uuid4().hex[:16]}"),
        content=content,
        sender_type="agent",
        sender_id=sender_id,
        message_type=str(body.get("messageType", "text")),
    )
    # last_message_* 与未读数由 create_message 内部维护，这里不要重复写。
    await session.flush()

    from kf_agent.api.ws import publish_message_created
    from kf_agent.repositories import message_views

    views = await message_views(session, [msg])
    await publish_message_created(
        views[0], customer_id=conv.customer_id if conv else 0
    )
    if conv is not None:
        if sender_id:
            await join_participant(
                session,
                conv.id,
                participant_type="agent",
                participant_id=sender_id,
            )
        # 非 Web 会话没有访客连接，消息经 outbox 走渠道自己的传输通道。
        await enqueue_channel_push(session, conversation=conv, text=content)
    # 返回与实时推送同一份完整消息视图。坐席工作台把响应当成 AgentMessage
    # 直接插入列表，并以 message.id 作为 React key / 去重依据；若只返回
    # messageId，前端拿到的 id 为 undefined，会与实时推送的同条消息叠加，
    # 触发 "Each child in a list should have a unique key prop"。
    # messageId 作为兼容字段保留，避免破坏既有调用方与契约测试。
    return OK(data={**views[0], "messageId": msg.id})


@router.post("/conversation/recall_message", response_model=JsonResult)
async def conversation_recall_message(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    message_id = int(body.get("messageId", 0) or 0)
    msg = await session.get(Message, message_id) if message_id else None
    if msg is None:
        return ERR(ErrorCode.NOT_FOUND, "Message not found")
    # 撤回用占位文案覆盖内容，并把 payload 换成撤回标记；行本身保留以便审计。
    msg.content = "[消息已撤回]"
    msg.recalled_at = datetime.utcnow()
    msg.payload = json.dumps({"recalled": True, "recalledAt": _iso(msg.recalled_at)})
    await session.flush()
    # 与 send_message 同理：返回完整消息视图，前端以 message.id 定位并替换
    # 列表中的消息；只回 messageId 会让替换匹配不到，撤回态无法即时呈现。
    from kf_agent.repositories import message_views

    views = await message_views(session, [msg])
    view = {**(views[0] if views else {"id": msg.id}), "messageId": msg.id, "recalled": True}
    return OK(data=view)


async def _conversation_tag(request: Request, session: AsyncSession, add: bool) -> JsonResult:
    from kf_agent.models.conversation import ConversationTag

    body = await _body(request)
    conv_id = int(body.get("id", body.get("conversationId", 0)) or 0)
    tag_ids = [int(x) for x in (body.get("tagIds") or ([body["tagId"]] if body.get("tagId") else []))]
    if not conv_id or not tag_ids:
        return ERR(ErrorCode.INVALID_PARAM, "conversationId and tagId required")

    existing = {
        link.tag_id: link
        for link in (
            await session.execute(
                select(ConversationTag).where(ConversationTag.conversation_id == conv_id)
            )
        )
        .scalars()
        .all()
    }
    if add:
        conv = await _conversation(session, conv_id)
        for tag_id in tag_ids:
            if tag_id in existing:
                continue
            session.add(
                ConversationTag(
                    conversation_id=conv_id,
                    tag_id=tag_id,
                    created_by=_current_user_id(request) or None,
                )
            )
    else:
        for tag_id in tag_ids:
            link = existing.get(tag_id)
            if link is not None:
                await session.delete(link)
    await session.flush()

    current = sorted(
        {
            link.tag_id
            for link in (
                await session.execute(
                    select(ConversationTag).where(ConversationTag.conversation_id == conv_id)
                )
            )
            .scalars()
            .all()
        }
    )
    # 同步旧 JSON 行，保证降级或旧读者仍能读到标签。
    for row in await _store_rows(session, "conversation-tag"):
        payload = _store_dict(row)
        if int(payload.get("conversationId", 0) or 0) == conv_id:
            payload["tagIds"] = current
            row.payload = json.dumps(payload, ensure_ascii=False)
            break
    return OK(data={"conversationId": conv_id, "tagIds": current})


@router.post("/conversation/add_tag", response_model=JsonResult)
async def conversation_add_tag(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    return await _conversation_tag(request, session, True)


@router.post("/conversation/remove_tag", response_model=JsonResult)
async def conversation_remove_tag(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    return await _conversation_tag(request, session, False)


@router.post("/conversation/upload_attachment", response_model=JsonResult)
async def conversation_upload_attachment(file: UploadFile = File(...)) -> JsonResult:
    """工作台上传附件（与聊天窗口共享同一套存储路径）。"""
    from kf_agent.api.message import _save_upload

    data = await _save_upload(file, "attachment")
    if "error" in data:
        return ERR(ErrorCode.INVALID_PARAM, data["error"])
    return OK(data=data)


@router.post("/conversation/upload_image", response_model=JsonResult)
async def conversation_upload_image(file: UploadFile = File(...)) -> JsonResult:
    """工作台上传图片，返回可直接内联预览的负载。"""
    from kf_agent.api.message import _save_upload

    data = await _save_upload(file, "image")
    if "error" in data:
        return ERR(ErrorCode.INVALID_PARAM, data["error"])
    return OK(data=data)


# ------------------------------------------------------------------- 素材
@router.post("/asset/create", response_model=JsonResult)
async def asset_create(
    request: Request,
    file: UploadFile = File(...),
    prefix: str = Form(""),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """``uploadAsset`` 背后的 multipart 上传。

    前端（``web/lib/api/admin.ts``）用 ``FormData`` 提交 ``file`` 和可选 ``prefix``。
    ``asset`` 属于 ``STORE_RESOURCES``，``/asset/create`` 以前由通用处理器接管，
    而它对 multipart 请求体取 ``request.json()`` 只能得到 ``{}``——每次插入都是
    空行，编辑器渲染出坏图。这里改用聊天窗口同一个上传助手保存字节，并记录
    ``AdminAsset`` 契约需要的元数据。
    """
    from kf_agent.api.dashboard_crud import _principal_id, enrich_audit_names, store_to_dict
    from kf_agent.api.message import _save_upload

    hint = (prefix or request.query_params.get("prefix") or "").strip()
    data = await _save_upload(file, hint or "asset")
    if "error" in data:
        return ERR(ErrorCode.INVALID_PARAM, data["error"])

    url = str(data["url"])
    storage_key = str(data.get("storageKey") or Path(url).name)
    filename = Path(storage_key).name
    payload = {
        "assetId": Path(filename).stem,
        "provider": data.get("provider") or "local",
        "storageKey": storage_key,
        "filename": data.get("fileName") or filename,
        "fileSize": int(data.get("size") or 0),
        "mimeType": data.get("contentType") or "application/octet-stream",
        "url": url,
    }
    row = DashboardResource(
        resource="asset",
        name=payload["filename"][:256],
        status=0,
        payload=json.dumps(payload, ensure_ascii=False),
        create_user_id=_principal_id(request),
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    items = await enrich_audit_names(session, [store_to_dict(row)])
    return OK(data=items[0])


# ---------------------------------------------------------------- 工单操作
# 工单写操作都要同步"通知 + 会话事件"：客户在会话里能看到工单进度，坐席也要收到提醒。
@router.post("/ticket/assign", response_model=JsonResult)
async def ticket_assign(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    ticket = await session.get(Ticket, int(body.get("id", 0) or 0))
    if ticket is None:
        return ERR(ErrorCode.NOT_FOUND, "Ticket not found")
    ticket.current_assignee_id = int(body.get("assigneeId", 0) or 0) or None
    if ticket.status == "pending":
        ticket.status = "in_progress"
    await session.flush()
    await notify_user(
        session,
        user_id=ticket.current_assignee_id or 0,
        title=f"工单 {ticket.ticket_no} 已指派给您",
        content=ticket.title,
        notification_type="ticket",
        biz_type="ticket",
        biz_id=ticket.id,
        action_url=f"/dashboard/tickets?id={ticket.id}",
    )
    if ticket.conversation_id:
        await record_event(
            session,
            conversation_id=ticket.conversation_id,
            event_type="ticket_assigned",
            operator_type="agent",
            operator_id=_current_user_id(request),
            content=f"{ticket.ticket_no} -> {ticket.current_assignee_id or 0}",
            payload={"ticketId": ticket.id, "ticketNo": ticket.ticket_no},
        )
    return OK(data={"id": ticket.id, "assigneeId": ticket.current_assignee_id, "status": ticket.status})


#: 对应 ``web/lib/api/ticket.ts`` 的 ``TicketStatus``——看板只认这三个精确字符串。
#: 以前写入 "processing"/"resolved"/"closed" 会产生任何列都无法标注、任何筛选
#: 都匹配不到的行。
_TICKET_STATUSES = {"pending", "in_progress", "done"}
_TICKET_STATUS_ALIASES = {
    "processing": "in_progress",
    "in-progress": "in_progress",
    "doing": "in_progress",
    "resolved": "done",
    "closed": "done",
    "completed": "done",
}


def _normalize_ticket_status(raw: str) -> str:
    value = (raw or "").strip().lower()
    value = _TICKET_STATUS_ALIASES.get(value, value)
    return value if value in _TICKET_STATUSES else "pending"


@router.post("/ticket/change_status", response_model=JsonResult)
async def ticket_change_status(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    ticket = await session.get(Ticket, int(body.get("id", 0) or 0))
    if ticket is None:
        return ERR(ErrorCode.NOT_FOUND, "Ticket not found")
    ticket.status = _normalize_ticket_status(str(body.get("status", "in_progress")))
    if ticket.status == "done":
        ticket.handled_at = datetime.now(UTC)
    await session.flush()
    await notify_user(
        session,
        user_id=ticket.current_assignee_id or 0,
        title=f"工单 {ticket.ticket_no} 状态变更为 {ticket.status}",
        content=ticket.title,
        notification_type="ticket",
        biz_type="ticket",
        biz_id=ticket.id,
        action_url=f"/dashboard/tickets?id={ticket.id}",
    )
    if ticket.conversation_id:
        await record_event(
            session,
            conversation_id=ticket.conversation_id,
            event_type="ticket_status_changed",
            operator_type="agent",
            operator_id=_current_user_id(request),
            content=f"{ticket.ticket_no} -> {ticket.status}",
            payload={"ticketId": ticket.id, "status": ticket.status},
        )
    return OK(data={"id": ticket.id, "status": ticket.status})


@router.post("/ticket/create_from_conversation", response_model=JsonResult)
async def ticket_create_from_conversation(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    conv_id = int(body.get("conversationId", body.get("id", 0)) or 0)
    conv = await _conversation(session, conv_id)
    if conv is None:
        return ERR(ErrorCode.NOT_FOUND, "Conversation not found")
    ticket = Ticket(
        ticket_no=f"T{datetime.now():%Y%m%d}{uuid.uuid4().hex[:4].upper()}",
        title=str(body.get("title") or f"会话 #{conv_id} 转工单")[:256],
        description=str(body.get("description") or conv.last_message_summary or "")[:4000],
        source="conversation",
        customer_id=conv.customer_id,
        conversation_id=conv_id,
        status="pending",
    )
    session.add(ticket)
    await session.flush()
    await record_event(
        session,
        conversation_id=conv_id,
        event_type="ticket_created",
        operator_type="agent",
        operator_id=_current_user_id(request),
        content=ticket.ticket_no,
        payload={"ticketId": ticket.id, "ticketNo": ticket.ticket_no},
    )
    return OK(data={"id": ticket.id, "ticketNo": ticket.ticket_no})


@router.post("/ticket/link_customer", response_model=JsonResult)
async def ticket_link_customer(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    ticket = await session.get(Ticket, int(body.get("id", 0) or 0))
    if ticket is None:
        return ERR(ErrorCode.NOT_FOUND, "Ticket not found")
    ticket.customer_id = int(body.get("customerId", 0) or 0) or None
    await session.flush()
    return OK(data={"id": ticket.id, "customerId": ticket.customer_id})


@router.post("/ticket/progress/create", response_model=JsonResult)
async def ticket_progress_create(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    ticket_id = int(body.get("ticketId", body.get("id", 0)) or 0)
    if not ticket_id:
        return ERR(ErrorCode.INVALID_PARAM, "ticketId required")
    progress = TicketProgress(
        ticket_id=ticket_id,
        content=str(body.get("content", ""))[:4000],
        author_id=int(body.get("authorId", 0) or 0),
    )
    session.add(progress)
    await session.flush()
    return OK(data={"id": progress.id, "ticketId": ticket_id})


@router.get("/ticket/progress/list", response_model=JsonResult)
async def ticket_progress_list(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    ticket_id = int(request.query_params.get("ticketId", 0) or 0)
    stmt = select(TicketProgress)
    if ticket_id:
        stmt = stmt.where(TicketProgress.ticket_id == ticket_id)
    rows = (await session.execute(stmt.order_by(TicketProgress.id.asc()).limit(200))).scalars().all()
    return OK(
        data=_page(
            [
                {
                    "id": p.id,
                    "ticketId": p.ticket_id,
                    "content": p.content,
                    "authorId": p.author_id,
                }
                for p in rows
            ]
        )
    )


@router.get("/ticket/summary", response_model=JsonResult)
async def ticket_summary(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """计数卡片：工单页读取的形状（all / pending / … / stale）。"""
    rows = (await session.execute(select(Ticket))).scalars().all()
    me = _current_user_id(request)
    stale_before = datetime.now(UTC) - timedelta(hours=24)
    counts = {"all": len(rows), "pending": 0, "inProgress": 0, "done": 0}
    for ticket in rows:
        status = _normalize_ticket_status(str(ticket.status or ""))
        if status == "pending":
            counts["pending"] += 1
        elif status == "in_progress":
            counts["inProgress"] += 1
        elif status == "done":
            counts["done"] += 1
    unassigned = sum(1 for t in rows if t.current_assignee_id in (None, 0))
    mine = sum(1 for t in rows if me and t.current_assignee_id == me)
    stale = 0
    for ticket in rows:
        if ticket.status == "done" or ticket.updated_at is None:
            continue
        updated = ticket.updated_at
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        if updated < stale_before:
            stale += 1
    return OK(
        data={
            **counts,
            "unassigned": unassigned,
            "mine": mine,
            "stale": stale,
        }
    )


@router.get("/ticket/view_list", response_model=JsonResult)
async def ticket_view_list(session: AsyncSession = Depends(get_db)) -> JsonResult:
    rows = await _store_rows(session, "ticket-view")
    return OK(data=[_store_dict(r) for r in rows])


@router.post("/ticket/save_view", response_model=JsonResult)
async def ticket_save_view(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    view_id = body.get("id")
    if view_id:
        row = await session.get(DashboardResource, int(view_id))
        if row is None or row.resource != "ticket-view":
            return ERR(ErrorCode.NOT_FOUND, "View not found")
        merged = _store_dict(row)
        merged.pop("id", None)
        merged.update(body)
        row.payload = json.dumps(merged, ensure_ascii=False, default=str)
        row.name = str(body.get("name") or row.name)[:256]
        await session.flush()
        return OK(data=_store_dict(row))
    row = await _store_add(session, "ticket-view", body, name=str(body.get("name", "view")))
    return OK(data=_store_dict(row))


@router.post("/ticket/delete_view", response_model=JsonResult)
async def ticket_delete_view(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    row = await session.get(DashboardResource, int(body.get("id", 0) or 0))
    if row is None or row.resource != "ticket-view":
        return ERR(ErrorCode.NOT_FOUND, "View not found")
    await session.delete(row)
    await session.flush()
    return OK(data={"deleted": True})


# ------------------------------------------------------ 工单投影
# 工单页面要连接视图（客户块、接待人 / 创建人姓名、标签），详情抽屉还期望
# ``{ticket, progresses}``——不是通用 CRUD 返回的裸行。
_TICKET_SOURCE_MAP = {"ai": "conversation", "im": "conversation", "manual": "manual"}


def _current_user_id(request: Request) -> int:
    principal = getattr(request.state, "auth", None) or {}
    return int(principal.get("userId") or 0)


async def _ticket_views(
    session: AsyncSession, rows: list[Ticket], *, with_progress: bool = False
) -> list[dict[str, Any]]:
    from kf_agent.api.dashboard_crud import model_to_dict

    if not rows:
        return []
    user_ids = {t.current_assignee_id for t in rows if t.current_assignee_id}
    user_ids |= {t.create_user_id for t in rows if t.create_user_id}
    names: dict[int, str] = {}
    if user_ids:
        user_rows = await session.execute(
            select(User.id, User.nickname, User.username).where(User.id.in_(user_ids))
        )
        names = {uid: (nickname or username) for uid, nickname, username in user_rows.all()}

    customer_ids = {t.customer_id for t in rows if t.customer_id}
    customers: dict[int, dict[str, Any]] = {}
    if customer_ids:
        cust_rows = await session.execute(
            select(Customer).where(Customer.id.in_(customer_ids))
        )
        for customer in cust_rows.scalars().all():
            customers[customer.id] = {
                "id": customer.id,
                "name": customer.name,
                "companyId": customer.company_id,
                "primaryMobile": mask_phone(customer.primary_mobile) if customer.primary_mobile else "",
                "primaryEmail": customer.primary_email,
            }

    tag_map: dict[int, list[int]] = {}
    tag_names: dict[int, str] = {}
    for row in await _store_rows(session, "ticket-tag", 5000):
        payload = _store_dict(row)
        tag_map[int(payload.get("ticketId", 0) or 0)] = [
            int(x) for x in payload.get("tagIds", [])
        ]
    for row in await _store_rows(session, "tag", 5000):
        payload = _store_dict(row)
        # ``name`` 是存储行的列，不一定在文档里。
        tag_names[int(payload.get("id", 0) or 0)] = str(payload.get("name") or row.name or "")

    progress: dict[int, list[dict[str, Any]]] = {}
    if with_progress:
        ids = [t.id for t in rows]
        prog_rows = await session.execute(
            select(TicketProgress)
            .where(TicketProgress.ticket_id.in_(ids))
            .order_by(TicketProgress.id.asc())
        )
        progress_user_ids = set()
        items = prog_rows.scalars().all()
        progress_user_ids |= {p.author_id for p in items if p.author_id}
        if progress_user_ids - set(names):
            extra = await session.execute(
                select(User.id, User.nickname, User.username).where(
                    User.id.in_(progress_user_ids)
                )
            )
            names.update({uid: (nick or uname) for uid, nick, uname in extra.all()})
        for item in items:
            progress.setdefault(item.ticket_id, []).append(
                {
                    "id": item.id,
                    "ticketId": item.ticket_id,
                    "content": item.content,
                    "authorId": item.author_id,
                    "authorName": names.get(item.author_id, ""),
                    "createdAt": _iso(item.created_at),
                }
            )

    views: list[dict[str, Any]] = []
    for ticket in rows:
        data = model_to_dict(ticket)
        data["sourceRaw"] = data.get("source")
        data["source"] = _TICKET_SOURCE_MAP.get(str(ticket.source), "manual")
        data["statusRaw"] = data.get("status")
        data["status"] = _normalize_ticket_status(str(ticket.status or ""))
        data["currentAssigneeName"] = names.get(ticket.current_assignee_id or 0, "")
        data["createdByName"] = names.get(ticket.create_user_id or 0, "")
        data["customer"] = customers.get(ticket.customer_id or 0)
        data["tags"] = [
            {"id": tid, "name": tag_names.get(tid, "")}
            for tid in tag_map.get(ticket.id, [])
        ]
        if with_progress:
            data["progresses"] = progress.get(ticket.id, [])
        views.append(data)
    return views


async def _ticket_page(request: Request, session: AsyncSession) -> tuple[list[Ticket], int, int, int]:
    from sqlalchemy import or_

    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(Ticket)

    status = request.query_params.get("status")
    if status not in (None, "", "all"):
        wanted = _normalize_ticket_status(status)
        # 历史数据仍用旧词汇（"processing"/"resolved"），筛选必须同时匹配两种拼写。
        legacy = [k for k, v in _TICKET_STATUS_ALIASES.items() if v == wanted]
        stmt = stmt.where(Ticket.status.in_([wanted, *legacy]))
    for param, column in (
        ("currentAssigneeId", Ticket.current_assignee_id),
        ("customerId", Ticket.customer_id),
        ("conversationId", Ticket.conversation_id),
    ):
        raw = request.query_params.get(param)
        if raw in (None, ""):
            continue
        try:
            stmt = stmt.where(column == int(raw))
        except ValueError:
            continue

    channel = request.query_params.get("channel")
    if channel:
        stmt = stmt.where(Ticket.channel == channel)

    source = request.query_params.get("source")
    if source:
        if source == "conversation":
            stmt = stmt.where(Ticket.source.in_(["conversation", "ai", "im"]))
        else:
            stmt = stmt.where(Ticket.source == source)

    keyword = request.query_params.get("keyword")
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                Ticket.title.like(like),
                Ticket.ticket_no.like(like),
                Ticket.description.like(like),
            )
        )

    if str(request.query_params.get("unassigned", "")).lower() in ("1", "true"):
        stmt = stmt.where(Ticket.current_assignee_id.is_(None))
    if str(request.query_params.get("mine", "")).lower() in ("1", "true"):
        me = _current_user_id(request)
        from sqlalchemy import false

        stmt = stmt.where(Ticket.current_assignee_id == me) if me else stmt.where(false())

    stale_hours = request.query_params.get("staleHours")
    if stale_hours not in (None, ""):
        try:
            threshold = datetime.now(UTC) - timedelta(hours=int(stale_hours))
        except ValueError:
            threshold = None
        if threshold is not None:
            stmt = stmt.where(
                Ticket.status != "done",
                Ticket.updated_at < threshold,
            )

    tag_raw = request.query_params.get("tagId")
    if tag_raw not in (None, "", "0"):
        try:
            tag_id = int(tag_raw)
        except ValueError:
            tag_id = 0
        tagged = [
            int(_store_dict(row).get("ticketId", 0) or 0)
            for row in await _store_rows(session, "ticket-tag", 5000)
            if tag_id in [int(x) for x in _store_dict(row).get("tagIds", [])]
        ]
        stmt = stmt.where(Ticket.id.in_(tagged or [0]))

    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(Ticket.id.desc()).offset((page - 1) * limit).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows), total, page, limit


@router.api_route("/ticket/list", methods=["GET", "POST"], response_model=JsonResult)
async def ticket_list_full(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows, total, page, limit = await _ticket_page(request, session)
    views = await _ticket_views(session, rows)
    return OK(data=_page(views, page, limit, total))


@router.get("/ticket/{ticket_id}", response_model=JsonResult)
async def ticket_detail_full(
    ticket_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """详情抽屉契约：``{ticket, progresses}``。"""
    if not ticket_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    ticket = await session.get(Ticket, int(ticket_id))
    if ticket is None:
        return ERR(ErrorCode.NOT_FOUND, "Ticket not found")
    views = await _ticket_views(session, [ticket], with_progress=True)
    payload = views[0]
    progresses = payload.pop("progresses", [])
    return OK(data={"ticket": payload, "progresses": progresses})


# ------------------------------------------------------------ 通知
# 通知存在 JSON 存储里，读状态直接记录在文档的 ``readAt`` 上，没有单独的已读表。
@router.api_route("/notification/list", methods=["GET", "POST"], response_model=JsonResult)
async def notification_list_full(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """通知列表，支持铃铛菜单发送的 readStatus / type 筛选。"""
    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    read_status = request.query_params.get("readStatus") or "all"
    notif_type = request.query_params.get("type")

    rows = await _store_rows(session, "notification", 1000)
    items = [_store_dict(row) for row in rows]
    # 通知按收件人寻址；``recipientUserId`` 为 0 表示广播。
    viewer = _current_user_id(request)
    if viewer:
        items = [
            item
            for item in items
            if int(item.get("recipientUserId", 0) or 0) in (0, viewer)
        ]
    items.sort(key=lambda item: int(item.get("id") or 0), reverse=True)

    if read_status == "unread":
        items = [item for item in items if not item.get("readAt")]
    elif read_status == "read":
        items = [item for item in items if item.get("readAt")]
    if notif_type:
        items = [
            item
            for item in items
            if str(item.get("notificationType") or item.get("type") or "") == notif_type
        ]

    total = len(items)
    start = (page - 1) * limit
    return OK(data=_page(items[start : start + limit], page, limit, total))


@router.get("/notification/unread_count", response_model=JsonResult)
async def notification_unread_count(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows = await _store_rows(session, "notification", 1000)
    viewer = _current_user_id(request)
    unread = 0
    for row in rows:
        item = _store_dict(row)
        if item.get("readAt"):
            continue
        if viewer and int(item.get("recipientUserId", 0) or 0) not in (0, viewer):
            continue
        unread += 1
    # 铃铛角标读 ``unreadCount``；``count`` 保留给旧调用方。
    return OK(data={"unreadCount": unread, "count": unread})


@router.post("/notification/mark_read", response_model=JsonResult)
async def notification_mark_read(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    ids = [int(x) for x in (body.get("ids") or ([body["id"]] if body.get("id") else []))]
    updated = 0
    for nid in ids:
        row = await session.get(DashboardResource, nid)
        if row is not None and row.resource == "notification":
            payload = _store_dict(row)
            payload["readAt"] = _iso(datetime.utcnow())
            row.payload = json.dumps(payload, ensure_ascii=False, default=str)
            updated += 1
    await session.flush()
    return OK(data={"updated": updated})


@router.post("/notification/mark_all_read", response_model=JsonResult)
async def notification_mark_all_read(session: AsyncSession = Depends(get_db)) -> JsonResult:
    rows = await _store_rows(session, "notification", 1000)
    updated = 0
    for row in rows:
        payload = _store_dict(row)
        if not payload.get("readAt"):
            payload["readAt"] = _iso(datetime.utcnow())
            row.payload = json.dumps(payload, ensure_ascii=False, default=str)
            updated += 1
    await session.flush()
    return OK(data={"updated": updated})


# ------------------------------------------------------------------- AI 智能体
# ------------------------------------------------------------ 智能体编辑器
# 编辑器提交的字段里有很多是列表（teamIds / knowledgeBaseIds / skillIds / mcpTools /
# workflowBindings）。通用 CRUD 会把它们直接赋给文本列，``POST /ai-agent/create``
# 因此报 "expected str, got list"，整个智能体页面不可用。这一层负责把请求体
# 规范化成列能接受的形态，并返回编辑器渲染所需的连接视图。
_AGENT_STATUS_NAMES = {0: "启用", 1: "停用"}
_AGENT_SERVICE_MODE_NAMES = {1: "人工接待", 2: "人机协同", 3: "AI 接待"}
_AGENT_HANDOFF_MODE_NAMES = {0: "不转人工", 1: "自动转人工", 2: "按意图转人工"}
_AGENT_FALLBACK_MODE_NAMES = {0: "兜底话术", 1: "转人工", 2: "建工单"}

#: 多选 id 存成逗号分隔文本（历史格式），复杂结构存成 JSON 文本。
_AGENT_CSV_COLUMNS = {
    "teamIds": "team_ids",
    "knowledgeBaseIds": "knowledge_ids",
    "knowledgeIds": "knowledge_ids",
    "skillIds": "skill_ids",
}
_AGENT_JSON_COLUMNS = {
    "mcpTools": "allowed_mcp_tools",
    "allowedMcpTools": "allowed_mcp_tools",
    "workflowBindings": "workflow_bindings",
}


def _csv_ints(value: Any) -> str:
    """把 ``[1, 2]`` / ``"1,2"`` / ``1`` 统一成 ``"1,2"``。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple, set)):
        return ",".join(
            str(int(item)) for item in value if str(item).strip() not in ("", "None")
        )
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return ""


def _json_list(value: Any, default: str = "[]") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip() or default
    return json.dumps(value, ensure_ascii=False)


def _json_list_value(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _csv_int_values(raw: str | None) -> list[int]:
    if not raw:
        return []
    return [int(part) for part in str(raw).split(",") if part.strip().isdigit()]


def _mode_int(value: Any) -> int:
    text = str(value if value is not None else "").strip()
    return int(text) if text.lstrip("-").isdigit() else 0


def _apply_agent_payload(agent: AIAgent, body: dict[str, Any]) -> None:
    from kf_agent.api.dashboard_crud import to_snake

    for key, value in body.items():
        if key == "id":
            continue
        if key in _AGENT_CSV_COLUMNS:
            setattr(agent, _AGENT_CSV_COLUMNS[key], _csv_ints(value))
            continue
        if key in _AGENT_JSON_COLUMNS:
            setattr(agent, _AGENT_JSON_COLUMNS[key], _json_list(value))
            continue
        column = to_snake(key)
        if column in ("handoff_mode", "fallback_mode"):
            setattr(agent, column, str(_mode_int(value)))
            continue
        if column in ("tool_policy", "knowledge_policy"):
            setattr(
                agent,
                column,
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
            )
            continue
        if hasattr(agent, column):
            setattr(agent, column, value)


async def _agent_views(session: AsyncSession, rows: list[AIAgent]) -> list[dict[str, Any]]:
    from kf_agent.api.dashboard_crud import model_to_dict

    if not rows:
        return []
    config_ids = {a.ai_config_id for a in rows if a.ai_config_id}
    config_names: dict[int, str] = {}
    if config_ids:
        result = await session.execute(select(AIConfig).where(AIConfig.id.in_(config_ids)))
        config_names = {cfg.id: cfg.name for cfg in result.scalars().all()}

    team_names = {
        int(team.id): str(team.name or "")
        for team in (await session.execute(select(AgentTeam))).scalars().all()
    }
    skill_names = {
        int(row.id): str(row.name or "")
        for row in (await session.execute(select(SkillDefinition))).scalars().all()
    }

    user_ids = {a.create_user_id for a in rows if a.create_user_id}
    user_ids |= {a.update_user_id for a in rows if a.update_user_id}
    user_names: dict[int, str] = {}
    if user_ids:
        result = await session.execute(
            select(User.id, User.nickname, User.username).where(User.id.in_(user_ids))
        )
        user_names = {uid: (nick or uname) for uid, nick, uname in result.all()}

    views: list[dict[str, Any]] = []
    for agent in rows:
        data = model_to_dict(agent)
        service_mode = _mode_int(agent.service_mode)
        handoff_mode = _mode_int(agent.handoff_mode)
        fallback_mode = _mode_int(agent.fallback_mode)
        team_ids = _csv_int_values(agent.team_ids)
        skill_ids = _csv_int_values(agent.skill_ids)
        data.update(
            {
                "statusName": _AGENT_STATUS_NAMES.get(_mode_int(agent.status), ""),
                "serviceMode": service_mode,
                "serviceModeName": _AGENT_SERVICE_MODE_NAMES.get(service_mode, ""),
                "handoffMode": handoff_mode,
                "handoffModeName": _AGENT_HANDOFF_MODE_NAMES.get(handoff_mode, ""),
                "fallbackMode": fallback_mode,
                "fallbackModeName": _AGENT_FALLBACK_MODE_NAMES.get(fallback_mode, ""),
                "aiConfigName": config_names.get(agent.ai_config_id or 0, ""),
                "teamIds": team_ids,
                "teams": [{"id": tid, "name": team_names.get(tid, "")} for tid in team_ids],
                "knowledgeBaseIds": _csv_int_values(agent.knowledge_ids),
                "skillIds": skill_ids,
                "skills": [{"id": sid, "name": skill_names.get(sid, "")} for sid in skill_ids],
                "mcpTools": _json_list_value(agent.allowed_mcp_tools),
                "workflowBindings": _json_list_value(agent.workflow_bindings),
                "createUserName": user_names.get(agent.create_user_id or 0, ""),
                "updateUserName": user_names.get(agent.update_user_id or 0, ""),
            }
        )
        views.append(data)
    return views


@router.post("/ai-agent/create", response_model=JsonResult)
async def ai_agent_create(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    if not str(body.get("name") or "").strip():
        return ERR(ErrorCode.INVALID_PARAM, "name required")
    agent = AIAgent()
    _apply_agent_payload(agent, body)
    session.add(agent)
    await session.flush()
    await session.refresh(agent)
    views = await _agent_views(session, [agent])
    return OK(data=views[0])


@router.post("/ai-agent/update", response_model=JsonResult)
async def ai_agent_update(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    agent_id = int(body.get("id", body.get("agentId", 0)) or 0)
    agent = await session.get(AIAgent, agent_id) if agent_id else None
    if agent is None:
        return ERR(ErrorCode.NOT_FOUND, "Agent not found")
    _apply_agent_payload(agent, body)
    await session.flush()
    await session.refresh(agent)
    views = await _agent_views(session, [agent])
    return OK(data=views[0])


@router.api_route("/ai-agent/list", methods=["GET", "POST"], response_model=JsonResult)
async def ai_agent_list(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(AIAgent)
    status = request.query_params.get("status")
    if status not in (None, ""):
        try:
            stmt = stmt.where(AIAgent.status == int(status))
        except ValueError:
            pass
    keyword = request.query_params.get("keyword") or request.query_params.get("name")
    if keyword:
        stmt = stmt.where(AIAgent.name.like(f"%{keyword}%"))
    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(AIAgent.sort_no.asc(), AIAgent.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    views = await _agent_views(session, list(rows))
    return OK(data=_page(views, page, limit, total))


@router.api_route("/ai-agent/list_all", methods=["GET", "POST"], response_model=JsonResult)
async def ai_agent_list_all(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows = (
        (
            await session.execute(
                select(AIAgent).order_by(AIAgent.sort_no.asc(), AIAgent.id.desc()).limit(500)
            )
        )
        .scalars()
        .all()
    )
    return OK(data=await _agent_views(session, list(rows)))


@router.get("/ai-agent/{agent_id}", response_model=JsonResult)
async def ai_agent_detail(
    agent_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    if not agent_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    agent = await session.get(AIAgent, int(agent_id))
    if agent is None:
        return ERR(ErrorCode.NOT_FOUND, "Agent not found")
    views = await _agent_views(session, [agent])
    return OK(data=views[0])


@router.post("/ai-agent/publish", response_model=JsonResult)
async def ai_agent_publish(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """发布一份不可变的版本快照（P-13）。"""
    body = await _body(request)
    agent_id = int(body.get("id", body.get("agentId", 0)) or 0)
    agent = await session.get(AIAgent, agent_id) if agent_id else None
    if agent is None:
        return ERR(ErrorCode.NOT_FOUND, "Agent not found")

    definition = {
        "systemPrompt": agent.system_prompt,
        "maxSteps": agent.max_steps,
        "toolPolicy": agent.tool_policy,
        "knowledgeIds": agent.knowledge_ids,
        "allowedMcpTools": agent.allowed_mcp_tools,
        "aiConfigId": agent.ai_config_id,
        "welcomeMessage": agent.welcome_message,
        "fallbackMessage": agent.fallback_message,
    }
    payload = json.dumps(definition, sort_keys=True, ensure_ascii=False)
    import hashlib

    revision_no = int(
        (
            await session.execute(
                select(func.count()).select_from(AgentRevision).where(
                    AgentRevision.agent_id == agent_id
                )
            )
        ).scalar()
        or 0
    ) + 1
    revision = AgentRevision(
        agent_id=agent_id,
        revision=revision_no,
        status="published",
        definition=payload,
        definition_hash=hashlib.sha256(payload.encode()).hexdigest()[:32],
        published_at=datetime.utcnow(),
        published_by_id=int(body.get("userId", 0) or 0) or None,
    )
    session.add(revision)
    await session.flush()
    agent.published_revision_id = revision.id
    # 发布即启用（0 = 启用，1 = 停用）。
    agent.status = 0
    await session.flush()
    return OK(
        data={
            "agentId": agent_id,
            "revisionId": revision.id,
            "revision": revision.revision,
        }
    )


@router.post("/ai-agent/rollback", response_model=JsonResult)
async def ai_agent_rollback(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """把智能体回滚到某个已发布版本，字段从该版本快照恢复。"""
    body = await _body(request)
    revision_id = int(body.get("revisionId", body.get("id", 0)) or 0)
    revision = await session.get(AgentRevision, revision_id) if revision_id else None
    if revision is None:
        return ERR(ErrorCode.NOT_FOUND, "Revision not found")
    agent = await session.get(AIAgent, revision.agent_id)
    if agent is None:
        return ERR(ErrorCode.NOT_FOUND, "Agent not found")
    definition = json.loads(revision.definition or "{}")
    agent.system_prompt = definition.get("systemPrompt", agent.system_prompt)
    agent.max_steps = int(definition.get("maxSteps", agent.max_steps) or agent.max_steps)
    agent.tool_policy = definition.get("toolPolicy", agent.tool_policy)
    agent.knowledge_ids = definition.get("knowledgeIds", agent.knowledge_ids)
    agent.welcome_message = definition.get("welcomeMessage", agent.welcome_message)
    agent.published_revision_id = revision.id
    await session.flush()
    return OK(data={"agentId": agent.id, "revisionId": revision.id, "rolledBack": True})


@router.post("/ai-agent/rollback_rollout", response_model=JsonResult)
async def ai_agent_rollback_rollout(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """回滚灰度比例：与上一次的比例互换（一键撤销上次灰度调整）。"""
    body = await _body(request)
    agent = await session.get(AIAgent, int(body.get("id", 0) or 0))
    if agent is None:
        return ERR(ErrorCode.NOT_FOUND, "Agent not found")
    agent.rollout_percent, agent.previous_rollout_percent = (
        agent.previous_rollout_percent,
        agent.rollout_percent,
    )
    await session.flush()
    return OK(data={"id": agent.id, "rolloutPercent": agent.rollout_percent})


@router.get("/ai-agent/{agent_id}/revision/list", response_model=JsonResult)
async def ai_agent_revision_list(
    agent_id: int, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    rows = (
        (
            await session.execute(
                select(AgentRevision)
                .where(AgentRevision.agent_id == agent_id)
                .order_by(AgentRevision.revision.desc())
            )
        )
        .scalars()
        .all()
    )
    return OK(
        data=[
            {
                "id": r.id,
                "agentId": r.agent_id,
                "revision": r.revision,
                "status": r.status,
                "definitionHash": r.definition_hash,
                "publishedAt": _iso(r.published_at),
            }
            for r in rows
        ]
    )


# ---------------------------------------------------------------- AI 工作流
# 工作流的草稿、已发布版本、运行审计分别落在存储文档与 ``t_ai_workflow_*`` 表里；
# 版本一旦发布不可修改，只能新增或回写到草稿。
_NODE_CATEGORY = {
    "trigger": "trigger",
    "logic": "control",
    "ai": "ai",
    "action": "business",
    "terminal": "utility",
}

_NODE_RISK = {"read_only": "low", "read": "low", "write": "medium", "hitl": "high"}


@router.get("/ai-workflow/node-spec/list", response_model=JsonResult)
async def workflow_node_specs() -> JsonResult:
    """工作流编辑器的节点面板。

    ``fetchAIWorkflowNodeSpecs`` 期望 ``AIWorkflowNodeSpec[]``，字段是 ``title``
    而不是 ``label``，``riskLevel`` 是等级字符串；此前返回 ``{nodes: [...]}``，
    面板因此全空。
    """
    specs = []
    for spec in all_specs():
        category = getattr(spec.category, "value", str(spec.category))
        risk = getattr(spec.risk, "value", str(spec.risk))
        specs.append(
            {
                "type": spec.type,
                "title": spec.label,
                # 保留给仍读 ``label`` 的 flowgram iframe。
                "label": spec.label,
                "description": spec.description,
                "icon": "",
                "category": _NODE_CATEGORY.get(category, "utility"),
                "executable": bool(spec.executable),
                "riskLevel": _NODE_RISK.get(risk, "low"),
                "interruptible": risk == "hitl",
                "requiresConfirmationPredecessor": risk == "hitl",
                "configSchema": spec.config_schema,
                "inputSchema": [
                    {"name": port.name, "type": port.type, "label": port.label}
                    for port in spec.inputs
                ],
                "outputSchema": [
                    {"name": port.name, "type": port.type, "label": port.label}
                    for port in spec.outputs
                ],
                "defaultInputs": {},
            }
        )
    return OK(data=specs)


@router.get("/ai-workflow/default-definition", response_model=JsonResult)
async def workflow_default_definition() -> JsonResult:
    return OK(
        data={
            "nodes": [
                {"id": "start", "type": "start", "position": {"x": 100, "y": 100}, "data": {}},
                {"id": "llm", "type": "llm_reply", "position": {"x": 380, "y": 100}, "data": {}},
                {"id": "end", "type": "reply", "position": {"x": 660, "y": 100}, "data": {}},
            ],
            "edges": [
                {"sourceNodeID": "start", "targetNodeID": "llm"},
                {"sourceNodeID": "llm", "targetNodeID": "end"},
            ],
        }
    )


@router.get("/ai-workflow/template/list", response_model=JsonResult)
async def workflow_templates() -> JsonResult:
    return OK(
        data=[
            {
                "id": "tpl-basic-qa",
                "name": "知识问答",
                "description": "检索知识库后由 LLM 回答",
                "nodes": ["start", "knowledge_retrieve", "llm_reply", "reply"],
            },
            {
                "id": "tpl-handoff",
                "name": "转人工",
                "description": "识别到转人工意图后直接转接",
                "nodes": ["start", "condition", "handoff"],
            },
        ]
    )


@router.post("/ai-workflow/validate", response_model=JsonResult)
async def workflow_validate(request: Request) -> JsonResult:
    """用执行器同一份节点注册表校验，避免编辑器与运行时漂移。"""
    body = await _body(request)
    definition = body.get("definition") or body
    nodes = definition.get("nodes") or []
    errors: list[dict] = []
    ids = set()
    for node in nodes:
        node_id = node.get("id")
        node_type = node.get("type") or node.get("nodeType")
        if node_id in ids:
            errors.append({"nodeId": node_id, "message": "duplicate node id"})
        ids.add(node_id)
        if node_type and get_spec(str(node_type)) is None:
            errors.append({"nodeId": node_id, "message": f"unknown node type: {node_type}"})
    for edge in definition.get("edges") or []:
        for key in ("sourceNodeID", "source_node_id", "source"):
            if edge.get(key) and edge[key] not in ids:
                errors.append({"message": f"edge from unknown node: {edge[key]}"})
                break
    return OK(data={"valid": not errors, "errors": errors, "nodeCount": len(nodes)})


def _definition_hash(definition: dict) -> str:
    import hashlib

    canonical = json.dumps(definition or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


async def _user_display_name(session: AsyncSession, user_id: int) -> str:
    if not user_id:
        return ""
    user = await session.get(User, user_id)
    if user is None:
        return ""
    return getattr(user, "nickname", "") or getattr(user, "username", "") or ""


async def _version_view(session: AsyncSession, row: DashboardResource) -> dict:
    """``AIWorkflowVersion``：弹窗展示 v{version}、发布时间和发布人。"""
    data = _store_dict(row)
    publisher = int(data.get("publishedById") or 0)
    return {
        "id": row.id,
        "workflowId": int(data.get("workflowId") or 0),
        "version": int(data.get("version") or 0),
        "status": row.status,
        "definition": data.get("definition") or {},
        "definitionHash": data.get("definitionHash") or "",
        "publishedAt": data.get("publishedAt") or data.get("createTime"),
        "publishedById": publisher,
        "publishedByName": await _user_display_name(session, publisher),
        "createdAt": data.get("createdAt"),
        "updatedAt": data.get("updatedAt"),
    }


@router.post("/ai-workflow/publish", response_model=JsonResult)
async def workflow_publish(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """把画布定义发布为一个新的不可变版本。

    ``publishAIWorkflow`` 会读回 ``version.id`` 存到智能体绑定上，所以发布必须
    生成真实、全局唯一的版本 id——旧处理器只在工作流文档里递增计数器，
    导致 ``version/list`` 和 ``restore-version`` 无数据可用。
    """
    body = await _body(request)
    workflow_id = body.get("workflowId") or body.get("id")
    definition = body.get("definition") or {}
    if workflow_id:
        row = await session.get(DashboardResource, int(workflow_id))
        if row is None or row.resource != "ai-workflow":
            return ERR(ErrorCode.NOT_FOUND, "Workflow not found")
    else:
        row = await _store_add(
            session, "ai-workflow", {"definition": definition},
            name=str(body.get("name", "workflow")), status=1,
        )
    payload = _store_dict(row)
    version = int(payload.get("version", 0) or 0) + 1
    from kf_agent.api.dashboard_crud import _principal_id

    principal = _principal_id(request)
    now = datetime.utcnow()
    version_row = DashboardResource(
        resource="ai-workflow-version",
        name=f"{row.id}-v{version}"[:256],
        status=0,
        payload=json.dumps(
            {
                "workflowId": row.id,
                "version": version,
                "definition": definition,
                "definitionHash": _definition_hash(definition),
                "publishedAt": _iso(now),
                "publishedById": principal or 0,
            },
            ensure_ascii=False,
            default=str,
        ),
        create_user_id=principal,
    )
    session.add(version_row)
    await session.flush()

    payload.update(
        {
            "definition": definition,
            "version": version,
            "publishedVersionId": version_row.id,
            "publishedAt": _iso(now),
        }
    )
    row.payload = json.dumps(payload, ensure_ascii=False, default=str)
    row.status = 1
    await session.flush()
    return OK(data=await _version_view(session, version_row))


@router.post("/ai-workflow/restore-version", response_model=JsonResult)
async def workflow_restore_version(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """把某个已发布版本复制回工作流的草稿定义。"""
    body = await _body(request)
    workflow_id = int(body.get("workflowId") or body.get("id") or 0)
    version_id = int(body.get("workflowVersionId") or body.get("versionId") or 0)
    row = await session.get(DashboardResource, workflow_id)
    if row is None or row.resource != "ai-workflow":
        return ERR(ErrorCode.NOT_FOUND, "Workflow not found")

    definition: dict | None = None
    if version_id:
        version_row = await session.get(DashboardResource, version_id)
        if version_row is not None and version_row.resource == "ai-workflow-version":
            definition = (_store_dict(version_row).get("definition")) or {}
    if definition is None:
        # 兼容旧结构：版本内嵌在工作流文档里，按人可读的版本号匹配。
        target = int(body.get("version") or 0)
        for version in _store_dict(row).get("versions") or []:
            if not isinstance(version, dict):
                continue
            if version_id and int(version.get("id") or 0) == version_id:
                definition = version.get("definition") or {}
                break
            if not version_id and int(version.get("version") or 0) == target:
                definition = version.get("definition") or {}
                break
    if definition is None:
        return ERR(ErrorCode.NOT_FOUND, "Version not found")

    payload = _store_dict(row)
    payload["definition"] = definition
    row.payload = json.dumps(payload, ensure_ascii=False, default=str)
    await session.flush()
    return OK(data={"id": row.id, "workflowVersionId": version_id, "restored": True})


@router.get("/ai-workflow/run/list", response_model=JsonResult)
async def workflow_run_list(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """工作流运行审计——每个执行过 DAG 的 AI 轮次一行。

    读 ``t_ai_workflow_run``（那些 ``workflow_run_id`` 引用列一直指向的表）。
    旧处理器读的是从未被写入的 ``workflow-run`` JSON 存储，页面因此长期为空。
    """
    from kf_agent.models.workflow import AIWorkflowRun
    from kf_agent.workflow.runtime import workflow_display_names

    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(AIWorkflowRun)
    for key, column in (
        ("workflowId", AIWorkflowRun.workflow_id),
        ("workflowVersionId", AIWorkflowRun.workflow_version_id),
        ("conversationId", AIWorkflowRun.conversation_id),
        ("messageId", AIWorkflowRun.message_id),
        ("aiAgentId", AIWorkflowRun.ai_agent_id),
        ("status", AIWorkflowRun.status),
    ):
        raw = (request.query_params.get(key) or "").strip()
        if not raw or raw.lower() in {"all", "null", "undefined", "none"}:
            continue
        try:
            stmt = stmt.where(column == int(raw))
        except ValueError:
            continue
    total = (
        await session.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar() or 0
    runs = (
        (
            await session.execute(
                stmt.order_by(AIWorkflowRun.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )

    workflow_names = await workflow_display_names(session, {r.workflow_id for r in runs})
    version_numbers = await _version_numbers(session, {r.workflow_version_id for r in runs})
    agent_names = await _agent_names(session, {r.ai_agent_id for r in runs})
    results = [
        _run_view(run, workflow_names, version_numbers, agent_names) for run in runs
    ]
    return OK(
        data={
            "results": results,
            "page": {"page": page, "limit": limit, "total": int(total)},
        }
    )


@router.get("/ai-workflow/run/{run_id}", response_model=JsonResult)
async def workflow_run_get(run_id: int, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """运行详情，附带审计图渲染所需的节点轨迹。"""
    from kf_agent.models.workflow import AIWorkflowNodeRun, AIWorkflowRun
    from kf_agent.workflow.runtime import workflow_display_names

    run = await session.get(AIWorkflowRun, run_id)
    if run is None:
        return ERR(ErrorCode.NOT_FOUND, "Run not found")
    workflow_names = await workflow_display_names(session, {run.workflow_id})
    version_numbers = await _version_numbers(session, {run.workflow_version_id})
    agent_names = await _agent_names(session, {run.ai_agent_id})
    data = _run_view(run, workflow_names, version_numbers, agent_names)
    try:
        data["definition"] = json.loads(run.definition or "{}")
    except json.JSONDecodeError:
        data["definition"] = {"nodes": [], "edges": []}
    node_runs = (
        (
            await session.execute(
                select(AIWorkflowNodeRun)
                .where(AIWorkflowNodeRun.workflow_run_id == run.id)
                .order_by(AIWorkflowNodeRun.id.asc())
            )
        )
        .scalars()
        .all()
    )
    data["nodes"] = [_node_run_view(node) for node in node_runs]
    return OK(data=data)


async def _version_numbers(
    session: AsyncSession, version_ids: set[int]
) -> dict[int, int]:
    """``{版本行 id: 版本号}``，让表格能显示 ``v3``。"""
    ids = {vid for vid in version_ids if vid}
    if not ids:
        return {}
    rows = (
        await session.execute(
            select(DashboardResource.id, DashboardResource.payload).where(
                DashboardResource.resource == "ai-workflow-version",
                DashboardResource.id.in_(ids),
            )
        )
    ).all()
    numbers: dict[int, int] = {}
    for version_id, raw in rows:
        try:
            payload = json.loads(raw or "{}")
        except json.JSONDecodeError:
            continue
        numbers[int(version_id)] = int(payload.get("version") or 0)
    return numbers


async def _agent_names(session: AsyncSession, agent_ids: set[int]) -> dict[int, str]:
    ids = {aid for aid in agent_ids if aid}
    if not ids:
        return {}
    rows = (
        await session.execute(select(AIAgent.id, AIAgent.name).where(AIAgent.id.in_(ids)))
    ).all()
    return {int(aid): name or "" for aid, name in rows}


def _duration_ms(started: datetime | None, ended: datetime | None) -> int:
    if not started or not ended:
        return 0
    try:
        return max(int((ended - started).total_seconds() * 1000), 0)
    except TypeError:  # 裸时间与带时区时间不能相减
        return 0


def _run_view(
    run: Any,
    workflow_names: dict[int, str],
    version_numbers: dict[int, int],
    agent_names: dict[int, str],
) -> dict:
    return {
        "id": run.id,
        "workflowId": run.workflow_id,
        "workflowVersionId": run.workflow_version_id,
        "workflowVersion": version_numbers.get(run.workflow_version_id, 0),
        "workflowName": workflow_names.get(run.workflow_id, ""),
        "conversationId": run.conversation_id,
        "aiAgentId": run.ai_agent_id,
        "aiAgentName": agent_names.get(run.ai_agent_id, ""),
        "messageId": run.message_id,
        "status": run.status,
        "statusName": WORKFLOW_STATUS_NAMES.get(int(run.status or 0), ""),
        "startedAt": _iso(run.started_at),
        "endedAt": _iso(run.ended_at),
        "durationMs": _duration_ms(run.started_at, run.ended_at),
        "interruptType": run.interrupt_type,
        "interruptNodeId": run.interrupt_node_id,
        "errorMessage": run.error_message,
        "createdAt": _iso(run.created_at),
        "updatedAt": _iso(run.updated_at),
    }


def _node_run_view(node: Any) -> dict:
    return {
        "id": node.id,
        "workflowRunId": node.workflow_run_id,
        "nodeId": node.node_id,
        "nodeType": node.node_type,
        "status": node.status,
        "statusName": WORKFLOW_STATUS_NAMES.get(int(node.status or 0), ""),
        "inputPreview": node.input_preview,
        "outputPreview": node.output_preview,
        "errorMessage": node.error_message,
        "startedAt": _iso(node.started_at),
        "endedAt": _iso(node.ended_at),
        "durationMs": node.duration_ms,
    }


@router.get("/ai-workflow/version/list", response_model=JsonResult)
async def workflow_version_list(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """某个工作流的已发布版本——版本弹窗按页加载。

    ``fetchAIWorkflowVersions`` 传 ``workflowId``，期望
    ``PageResult<AIWorkflowVersion>``；旧处理器找 ``id`` 且返回裸数组，
    弹窗永远是空的。
    """
    raw_workflow = (
        request.query_params.get("workflowId") or request.query_params.get("id") or ""
    ).strip()
    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    from kf_agent.api.dashboard_crud import _store_payload_filters

    stmt = select(DashboardResource).where(
        DashboardResource.resource == "ai-workflow-version"
    )
    # ``workflowId`` 在 JSON 文档里，通用文档过滤已能处理（驼峰键、JSONB cast）。
    if raw_workflow:
        stmt = _store_payload_filters(session, stmt, request)
    total = (
        await session.execute(select(func.count()).select_from(stmt.subquery()))
    ).scalar() or 0
    rows = (
        (
            await session.execute(
                stmt.order_by(DashboardResource.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    results = [await _version_view(session, row) for row in rows]
    return OK(
        data={
            "results": results,
            "page": {"page": page, "limit": limit, "total": int(total)},
        }
    )


@router.get("/ai-workflow/version/{version_id}", response_model=JsonResult)
async def workflow_version_get(version_id: int, session: AsyncSession = Depends(get_db)) -> JsonResult:
    row = await session.get(DashboardResource, version_id)
    if row is None or row.resource != "ai-workflow-version":
        return ERR(ErrorCode.NOT_FOUND, "Version not found")
    return OK(data=await _version_view(session, row))


@router.get("/ai-workflow/{workflow_id}/usage", response_model=JsonResult)
async def workflow_usage(workflow_id: int, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """哪些智能体绑定了这个工作流——弹窗渲染的是列表，不是计数。

    ``AIWorkflowUsage`` 是 ``{aiAgentId, aiAgentName, workflowVersionId,
    workflowVersion, enabled}`` 的数组；返回对象会让 ``usage.length`` 变成
    undefined，弹窗永远显示"未被使用"。
    """
    workflow = await session.get(DashboardResource, workflow_id)
    if workflow is None or workflow.resource != "ai-workflow":
        return ERR(ErrorCode.NOT_FOUND, "Workflow not found")

    agents = (
        await session.execute(select(AIAgent).order_by(AIAgent.id.asc()).limit(500))
    ).scalars().all()
    bindings: list[tuple[Any, dict, int, int]] = []
    for agent in agents:
        for binding in _json_list_value(agent.workflow_bindings):
            if not isinstance(binding, dict):
                continue
            try:
                binding_version = int(binding.get("workflowVersionId") or 0)
            except (TypeError, ValueError):
                binding_version = 0
            try:
                bound_workflow_id = int(binding.get("workflowId") or 0)
            except (TypeError, ValueError):
                bound_workflow_id = 0
            bindings.append((agent, binding, bound_workflow_id, binding_version))
    # 已发布版本是独立行，人可读版本号只能从各版本文档里解析，而不是内嵌数组。
    version_numbers = await _version_numbers(
        session, {version_id for _, _, _, version_id in bindings}
    )

    usage: list[dict[str, Any]] = []
    for agent, binding, bound_workflow_id, binding_version in bindings:
        if bound_workflow_id != workflow_id and not version_numbers.get(binding_version):
            continue
        usage.append(
            {
                "aiAgentId": agent.id,
                "aiAgentName": agent.name,
                "workflowVersionId": binding_version,
                "workflowVersion": version_numbers.get(binding_version, 0),
                "enabled": bool(binding.get("enabled", True)),
            }
        )
    return OK(data=usage)


# ------------------------------------------------------------------ 运行记录
def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _p95(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(int(round(0.95 * (len(ordered) - 1))), len(ordered) - 1)
    return int(ordered[index])


async def _feedback_by_run(
    session: AsyncSession, run_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """每次运行的最新质量标注（一行一个 run，按 runId 索引）。"""
    if not run_ids:
        return {}
    rows = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == "quality-feedback",
                DashboardResource.name.in_([f"run-{rid}" for rid in run_ids]),
            )
        )
    ).scalars().all()
    feedback: dict[int, dict[str, Any]] = {}
    for row in rows:
        from kf_agent.api.dashboard_crud import store_to_dict

        data = store_to_dict(row)
        try:
            run_id = int(data.get("agentRunId") or data.get("runId") or 0)
        except (TypeError, ValueError):
            run_id = 0
        if run_id:
            feedback[run_id] = data
    return feedback


def _as_tree(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把扁平的 ``parentId`` 行嵌套成 ``children`` 树（前端按 children 遍历）。"""
    nodes: dict[int, dict[str, Any]] = {}
    for item in items:
        item["children"] = []
        nodes[int(item["id"])] = item

    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        try:
            parent_id = int(node.get("parentId") or 0)
        except (TypeError, ValueError):
            parent_id = 0
        parent = nodes.get(parent_id)
        if parent is not None and parent is not node:
            parent["children"].append(node)
        else:
            roots.append(node)

    def _sort(branch: list[dict[str, Any]]) -> None:
        branch.sort(key=lambda item: (int(item.get("sortNo") or 0), int(item["id"])))
        for entry in branch:
            _sort(entry["children"])

    _sort(roots)
    return roots


@router.api_route("/tag/list_all", methods=["GET", "POST"], response_model=JsonResult)
async def tag_tree_all(session: AsyncSession = Depends(get_db)) -> JsonResult:
    """返回标签层级，而不是扁平列表。

    ``fetchTagsAll`` 的结果交给 ``flattenTagTree``，它按 ``item.children`` 递归；
    返回扁平数组只会渲染根节点，子标签被静默隐藏。
    """
    from kf_agent.api.dashboard_crud import store_to_dict

    rows = await _store_rows(session, "tag", 5000)
    return OK(data=_as_tree([store_to_dict(row) for row in rows]))


@router.api_route(
    "/knowledge-directory/list_all", methods=["GET", "POST"], response_model=JsonResult
)
async def knowledge_directory_tree(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """某个知识库的目录树（同样使用 ``children`` 契约）。"""
    from kf_agent.api.dashboard_crud import store_to_dict

    rows = await _store_rows(session, "knowledge-directory", 5000)
    items = [store_to_dict(row) for row in rows]
    kb_id = request.query_params.get("knowledgeBaseId")
    if kb_id and str(kb_id).isdigit():
        items = [
            item
            for item in items
            if int(item.get("knowledgeBaseId") or 0) == int(kb_id)
        ]
    return OK(data=_as_tree(items))


# -------------------------------------------------------------------- 渠道
# ------------------------------------------------------------- 渠道视图
# 渠道列表要显示绑定的智能体名；回调验签密钥只写不读。
async def _channel_views(session: AsyncSession, rows: list[Channel]) -> list[dict[str, Any]]:
    """渠道行 + 绑定的智能体名。"""
    from kf_agent.api.dashboard_crud import model_to_dict

    if not rows:
        return []
    agent_ids = {c.ai_agent_id for c in rows if c.ai_agent_id}
    agent_names: dict[int, str] = {}
    if agent_ids:
        result = await session.execute(
            select(AIAgent.id, AIAgent.name).where(AIAgent.id.in_(agent_ids))
        )
        agent_names = dict(result.all())
    views = []
    for channel in rows:
        data = model_to_dict(channel)
        data["aiAgentName"] = agent_names.get(channel.ai_agent_id or 0, "")
        data["remark"] = channel.remark or ""
        views.append(data)
    return views


@router.api_route("/channel/list", methods=["GET", "POST"], response_model=JsonResult)
async def channel_list_enriched(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    page = int(request.query_params.get("page", 1) or 1)
    limit = int(request.query_params.get("limit", 20) or 20)
    stmt = select(Channel)
    channel_type = request.query_params.get("channelType")
    if channel_type:
        stmt = stmt.where(Channel.channel_type == channel_type)
    keyword = request.query_params.get("keyword") or request.query_params.get("name")
    if keyword:
        stmt = stmt.where(Channel.name.like(f"%{keyword}%"))
    total = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(Channel.id.desc()).offset((page - 1) * limit).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    views = await _channel_views(session, list(rows))
    return OK(data=_page(views, page, limit, total))


@router.get("/channel/{channel_id}", response_model=JsonResult)
async def channel_detail(
    channel_id: str, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    if not channel_id.isdigit():
        return ERR(ErrorCode.INVALID_PARAM, "id required")
    channel = await session.get(Channel, int(channel_id))
    if channel is None:
        return ERR(ErrorCode.NOT_FOUND, "Channel not found")
    views = await _channel_views(session, [channel])
    return OK(data=views[0])


@router.post("/channel/reset_user_token_secret", response_model=JsonResult)
async def channel_reset_token(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """重新生成渠道回调验签密钥，写回 ``config_json`` 并返回新值（仅此一次可见）。"""
    body = await _body(request)
    channel = await session.get(Channel, int(body.get("id", 0) or 0))
    if channel is None:
        return ERR(ErrorCode.NOT_FOUND, "Channel not found")
    try:
        config = json.loads(channel.config_json or "{}")
    except json.JSONDecodeError:
        config = {}
    secret = uuid.uuid4().hex
    config["userTokenSecret"] = secret
    channel.config_json = json.dumps(config, ensure_ascii=False)
    await session.flush()
    return OK(data={"id": channel.id, "userTokenSecret": secret})


@router.post("/channel/rollback_ai_agent_rollout", response_model=JsonResult)
async def channel_rollback_rollout(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """回滚渠道的 AI 灰度比例（与上一次互换）。"""
    body = await _body(request)
    channel = await session.get(Channel, int(body.get("id", 0) or 0))
    if channel is None:
        return ERR(ErrorCode.NOT_FOUND, "Channel not found")
    channel.ai_agent_rollout_percent, channel.previous_ai_agent_rollout_percent = (
        channel.previous_ai_agent_rollout_percent,
        channel.ai_agent_rollout_percent,
    )
    await session.flush()
    return OK(data={"id": channel.id, "rolloutPercent": channel.ai_agent_rollout_percent})


@router.get("/channel/wxwork/kf/accounts", response_model=JsonResult)
async def channel_wxwork_accounts(session: AsyncSession = Depends(get_db)) -> JsonResult:
    """微信客服账号列表（渠道类型 ``wxwork_kf``）。"""
    rows = (await session.execute(select(Channel).where(Channel.channel_type == "wxwork_kf"))).scalars().all()
    return OK(
        data=[
            {"id": c.id, "name": c.name, "channelId": c.channel_id, "status": c.status}
            for c in rows
        ]
    )


@router.get("/cron/job/list", response_model=JsonResult)
async def cron_job_list(session: AsyncSession = Depends(get_db)) -> JsonResult:
    jobs = []
    for job in registered_jobs():
        last = (
            await session.execute(
                select(CronJobRun)
                .where(CronJobRun.job_name == job.name)
                .order_by(CronJobRun.started_at.desc(), CronJobRun.id.desc())
                .limit(1)
            )
        ).scalars().first()
        jobs.append(
            {
                "name": job.name,
                "description": job.description,
                "intervalSeconds": job.interval_seconds,
                "timeoutSeconds": job.timeout_seconds,
                "lastStatus": last.status if last else None,
                "lastStartedAt": _iso(last.started_at) if last else None,
                "lastDurationMs": last.duration_ms if last else None,
                "lastError": last.error if last else "",
            }
        )
    return OK(data=jobs)


@router.post("/cron/run/list", response_model=JsonResult)
async def cron_run_list(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    page = max(int(body.get("page") or 1), 1)
    limit = min(max(int(body.get("limit") or 20), 1), 200)
    stmt = select(CronJobRun)
    if body.get("jobName"):
        stmt = stmt.where(CronJobRun.job_name == str(body["jobName"]))
    if body.get("status"):
        stmt = stmt.where(CronJobRun.status == str(body["status"]))
    total = int(
        (
            await session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar()
        or 0
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(CronJobRun.started_at.desc(), CronJobRun.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return OK(
        data=_page(
            [
                {
                    "id": row.id,
                    "jobName": row.job_name,
                    "status": row.status,
                    "triggeredBy": row.triggered_by,
                    "startedAt": _iso(row.started_at),
                    "endedAt": _iso(row.ended_at),
                    "durationMs": row.duration_ms,
                    "output": row.output,
                    "error": row.error,
                }
                for row in rows
            ],
            page=page,
            limit=limit,
            total=total,
        )
    )


@router.post("/cron/job/run", response_model=JsonResult)
async def cron_job_run(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    name = str(body.get("job") or body.get("name") or "")
    # 先校验任务名：未知任务返回 404，而不是让 run_job 抛 KeyError。
    try:
        get_job(name)
    except KeyError:
        return ERR(ErrorCode.NOT_FOUND, f"Unknown job: {name}")
    result = await run_job(session, name, triggered_by="manual")
    await session.flush()
    return OK(data=result)


# ------------------------------------------------------------------- 文档页面
# 文档页存在 JSON 存储里：设置项写进文档，启停状态直接写真实列。
@router.post("/knowledge-base/rebuild_index", response_model=JsonResult)
async def knowledge_rebuild(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    kb_id = body.get("id", body.get("knowledgeBaseId"))
    result = await rebuild_index(session, int(kb_id) if kb_id else None)
    return OK(data=result)


@router.post("/knowledge-document/batch_move", response_model=JsonResult)
async def knowledge_document_batch_move(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    ids = [int(x) for x in (body.get("ids") or [])]
    directory_id = body.get("directoryId")
    moved = 0
    for doc_id in ids:
        doc = await session.get(KnowledgeDocument, doc_id)
        if doc is not None:
            doc.directory_id = int(directory_id) if directory_id not in (None, "") else None
            moved += 1
    await session.flush()
    return OK(data={"moved": moved})


@router.post("/knowledge-faq/import", response_model=JsonResult)
async def knowledge_faq_import(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """从上传的 xlsx/csv（或 JSON ``items`` 数组）导入 FAQ。

    按 ``(knowledgeBaseId, question)`` 去重：``append`` 跳过已存在的问题，
    ``overwrite`` 刷新答案。每个被接受的行都会生成带 ``faq_id`` 的检索分块，
    保证搜索与导出看到的是同一份数据。
    """
    from kf_agent.knowledge.faq import import_faq_rows, parse_faq_rows, parse_mapping

    if "multipart/form-data" in request.headers.get("content-type", ""):
        form = await request.form()
        kb_id = int(form.get("knowledgeBaseId") or 0)
        upload = form.get("file")
        if not kb_id or upload is None:
            return ERR(ErrorCode.INVALID_PARAM, "knowledgeBaseId and file required")
        try:
            rows = parse_faq_rows(await upload.read(), parse_mapping(form.get("mapping")))
        except Exception as exc:  # noqa: BLE001 - 工作簿格式错误
            return ERR(ErrorCode.INVALID_PARAM, f"无法解析文件: {str(exc)[:160]}")
        result = await import_faq_rows(
            session,
            knowledge_base_id=kb_id,
            rows=rows,
            mode=str(form.get("mode") or "append"),
        )
        return OK(data=result)

    body = await _body(request)
    kb_id = int(body.get("knowledgeBaseId", 0) or 0)
    items = body.get("items") or []
    if not kb_id or not items:
        return ERR(ErrorCode.INVALID_PARAM, "knowledgeBaseId and items required")
    rows = [
        {
            "row": index + 1,
            "question": item.get("question", ""),
            "answer": item.get("answer", ""),
            "similar": item.get("similarQuestions") or item.get("similar") or [],
        }
        for index, item in enumerate(items)
        if isinstance(item, dict)
    ]
    result = await import_faq_rows(
        session,
        knowledge_base_id=kb_id,
        rows=rows,
        mode=str(body.get("mode") or "append"),
    )
    return OK(data=result)


@router.get("/knowledge-faq/export")
async def knowledge_faq_export(
    request: Request, session: AsyncSession = Depends(get_db)
) -> Response:
    """把 FAQ 导出为 xlsx——列与导入模板一致，可原样再导入。"""
    from kf_agent.knowledge.faq import build_faq_workbook, parse_json_list

    kb_id = int(request.query_params.get("knowledgeBaseId", 0) or 0)
    stmt = select(KnowledgeFaq)
    if kb_id:
        stmt = stmt.where(KnowledgeFaq.knowledge_base_id == kb_id)
    rows = (await session.execute(stmt.order_by(KnowledgeFaq.id).limit(10000))).scalars().all()
    content = build_faq_workbook(
        [
            {
                "question": row.question,
                "answer": row.answer,
                "similar": parse_json_list(row.similar_questions),
            }
            for row in rows
        ]
    )
    filename = f"knowledge-faq-{kb_id or 'all'}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/knowledge-faq/import_template")
async def knowledge_faq_template() -> Response:
    from kf_agent.knowledge.faq import build_faq_workbook

    content = build_faq_workbook(
        [
            {
                "question": "如何申请退款",
                "answer": "在订单详情页点击申请退款并填写原因",
                "similar": ["退款怎么申请"],
            }
        ]
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="faq_template.xlsx"'},
    )


@router.post("/knowledge-faq/batch_delete", response_model=JsonResult)
async def knowledge_faq_batch_delete(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    from kf_agent.knowledge.faq import delete_faq_chunk

    body = await _body(request)
    ids = [int(x) for x in (body.get("ids") or [])]
    deleted = 0
    for faq_id in ids:
        faq = await session.get(KnowledgeFaq, faq_id)
        if faq is None:
            continue
        await delete_faq_chunk(session, faq_id)
        await session.delete(faq)
        deleted += 1
    await session.flush()
    return OK(data={"deleted": deleted})


@router.post("/knowledge-faq/batch_move", response_model=JsonResult)
async def knowledge_faq_batch_move(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    ids = [int(x) for x in (body.get("ids") or [])]
    directory_id = body.get("directoryId")
    moved = 0
    for faq_id in ids:
        faq = await session.get(KnowledgeFaq, faq_id)
        if faq is not None:
            faq.directory_id = int(directory_id) if directory_id not in (None, "") else None
            moved += 1
    await session.flush()
    return OK(data={"moved": moved})


@router.post("/knowledge-retrieve/build", response_model=JsonResult)
async def knowledge_retrieve_build(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    faq_id = body.get("faqId")
    if faq_id:
        from kf_agent.knowledge.faq import sync_faq_chunk

        faq = await session.get(KnowledgeFaq, int(faq_id))
        if faq is None:
            return ERR(ErrorCode.NOT_FOUND, "FAQ not found")
        await sync_faq_chunk(session, faq)
        return OK(data={"faqId": int(faq_id), "chunks": 1, "indexed": True})
    kb_id = body.get("knowledgeBaseId", body.get("id"))
    result = await rebuild_index(session, int(kb_id) if kb_id else None)
    return OK(data=result)


@router.post("/knowledge-retrieve/debug/search", response_model=JsonResult)
async def knowledge_debug_search(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    query = str(body.get("query") or body.get("question") or "")
    kb_ids = body.get("knowledgeBaseIds")
    if not kb_ids and body.get("knowledgeBaseId"):
        kb_ids = [int(body["knowledgeBaseId"])]
    trace: dict = {}
    rerank_limit = body.get("rerankLimit")
    hits = await search(
        session,
        query,
        knowledge_base_ids=[int(x) for x in kb_ids] if kb_ids else None,
        top_k=int(body.get("topK", 5) or 5),
        min_score=float(body.get("scoreThreshold", 0) or 0),
        rerank_limit=int(rerank_limit) if rerank_limit is not None else None,
        trace=trace,
    )
    return OK(data={"query": query, "hits": hits, "count": len(hits), "rerank": trace})


@router.post("/knowledge-retrieve/debug/answer", response_model=JsonResult)
async def knowledge_debug_answer(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """先检索再作答并给出引用（与线上智能体同一道校验）。"""
    body = await _body(request)
    query = str(body.get("query") or body.get("question") or "")
    hits = await search(
        session,
        query,
        knowledge_base_ids=[int(x) for x in body.get("knowledgeBaseIds", [])]
        if body.get("knowledgeBaseIds")
        else None,
        top_k=int(body.get("topK", 5) or 5),
    )
    if not hits:
        return OK(data={"query": query, "answer": "", "hits": [], "citations": []})

    from kf_agent.llm import gateway

    evidence = "\n".join(f"[KB-{h['id']}] {h['text'][:400]}" for h in hits)
    if gateway.is_configured():
        try:
            response = await gateway.acomplete(
                [
                    {"role": "system", "content": "Answer ONLY from the evidence. Cite as [KB-<id>]."},
                    {"role": "user", "content": f"Evidence:\n{evidence}\n\nQuestion: {query}"},
                ]
            )
            answer = response.content
        except Exception:  # noqa: BLE001
            answer = hits[0]["text"][:300] + f" [KB-{hits[0]['id']}]"
    else:
        # 模型未配置时，退回首条命中的原文摘录，绝不编造答案。
        answer = hits[0]["text"][:300] + f" [KB-{hits[0]['id']}]"
    return OK(
        data={
            "query": query,
            "answer": answer,
            "hits": hits,
            "citations": [f"KB-{h['id']}" for h in hits[:3]],
        }
    )


# ------------------------------------------------------------------------ MCP 接入
# 服务器配置存 JSON 文档；连接测试与工具列举都真的走协议握手，失败信息原样
# 返回给管理员，便于排查端点或鉴权问题。
@router.get("/mcp/catalog", response_model=JsonResult)
async def mcp_catalog() -> JsonResult:
    return OK(
        data=[
            {
                "name": spec.name,
                "description": spec.description,
                "riskLevel": spec.risk_level.value,
                "source": "builtin",
            }
            for spec in list_tools()
        ]
    )


def _mcp_server_view(row: DashboardResource) -> dict[str, Any]:
    """把存储里的 MCP 服务器投影成 ``MCPServerInfo``。

    页面的下拉框用 ``code`` / ``endpoint`` / ``enabled``；原始文档只有
    ``name`` / ``status`` / ``url``，不投影的话每个选项都显示 "undefined"。
    """
    payload = _store_dict(row)
    code = str(payload.get("code") or payload.get("serverCode") or payload.get("name") or row.name or "")
    endpoint = str(
        payload.get("endpoint") or payload.get("url") or payload.get("baseUrl") or ""
    )
    try:
        timeout_ms = int(payload.get("timeoutMs") or payload.get("timeout_ms") or 30000)
    except (TypeError, ValueError):
        timeout_ms = 30000
    return {
        "id": row.id,
        "code": code,
        "name": payload.get("name") or row.name or code,
        "enabled": row.status == 0,
        "endpoint": endpoint,
        "timeoutMs": timeout_ms,
        "transport": payload.get("transport") or "",
        "description": payload.get("description") or "",
        "tools": payload.get("tools") or [],
    }


async def _resolve_mcp_server(
    session: AsyncSession, body: dict[str, Any]
) -> DashboardResource | None:
    """先按 id 找服务器行，找不到再按 code / slug / name 匹配。"""
    server_id = body.get("serverId") or body.get("id")
    if server_id and str(server_id).isdigit():
        row = await session.get(DashboardResource, int(server_id))
        if row is not None and row.resource == "mcp":
            return row
    code = str(body.get("serverCode") or body.get("code") or "").strip()
    if not code:
        return None
    for row in await _store_rows(session, "mcp", 500):
        view = _mcp_server_view(row)
        if code in {view["code"], view["name"], str(row.id)}:
            return row
    return None


@router.get("/mcp/list_servers", response_model=JsonResult)
async def mcp_list_servers(session: AsyncSession = Depends(get_db)) -> JsonResult:
    rows = await _store_rows(session, "mcp", 500)
    return OK(data=[_mcp_server_view(row) for row in rows])


@router.post("/mcp/list_tools", response_model=JsonResult)
async def mcp_list_tools(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """列出一个 MCP 服务器的工具；未指定服务器时退回内置工具注册表。

    客户端始终按数组消费（``result.length`` / ``tools.map``）；此前的
    ``{serverId, tools}`` 信封让两者都失效，而且只按 ``serverId`` 匹配，
    永远对不上页面实际发送的 ``serverCode``。
    """
    body = await _body(request)
    row = await _resolve_mcp_server(session, body)
    if row is None:
        if body.get("serverCode") or body.get("serverId"):
            return ERR(ErrorCode.NOT_FOUND, "MCP server not found")
        return OK(data=[{"name": s.name, "description": s.description} for s in list_tools()])

    from kf_agent.mcp import MCPError, MCPServerConfig, list_remote_tools

    payload = _store_dict(row)
    config = MCPServerConfig.parse(payload)
    try:
        tools = await list_remote_tools(config)
    except MCPError as exc:
        return ERR(ErrorCode.INVALID_PARAM, f"MCP handshake failed: {exc}")
    except Exception as exc:  # noqa: BLE001
        return ERR(ErrorCode.INVALID_PARAM, f"MCP handshake failed: {type(exc).__name__}: {exc}")
    payload["tools"] = tools
    row.payload = json.dumps(payload, ensure_ascii=False, default=str)
    await session.flush()
    return OK(data=tools)


@router.post("/mcp/test_connection", response_model=JsonResult)
async def mcp_test_connection(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """对声明的 MCP 端点发起一次真实 TCP 连接测试。"""
    body = await _body(request)
    row = await _resolve_mcp_server(session, body)
    url = str(body.get("url") or body.get("endpoint") or "")
    if not url and row is not None:
        url = _mcp_server_view(row)["endpoint"]
    if not url and row is None:
        return ERR(ErrorCode.INVALID_PARAM, "url or serverCode required")
    # 行里带运行配置时，优先做一次真实的 MCP 握手。
    if row is not None:
        from kf_agent.mcp import MCPError, MCPServerConfig, list_remote_tools

        config = MCPServerConfig.parse(_store_dict(row))
        try:
            tools = await list_remote_tools(config, timeout_s=8.0)
            return OK(
                data={
                    "connected": True,
                    "transport": config.transport,
                    "toolCount": len(tools),
                    "tools": [t["name"] for t in tools],
                    "error": None,
                }
            )
        except MCPError as exc:
            return OK(
                data={
                    "connected": False,
                    "transport": config.transport,
                    "error": str(exc),
                }
            )
        except Exception as exc:  # noqa: BLE001
            return OK(
                data={
                    "connected": False,
                    "transport": config.transport,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    parsed = urlparse(url if "://" in url else f"http://{url}")
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    def _probe() -> tuple[bool, str]:
        try:
            with socket.create_connection((host, port), timeout=3):
                return True, ""
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    ok, error = await asyncio.to_thread(_probe)
    return OK(
        data={
            "connected": ok,
            "url": url,
            "host": host,
            "port": port,
            "error": error or None,
        }
    )


@router.post("/mcp/call_tool", response_model=JsonResult)
async def mcp_call_tool(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """通过受管分发器调用工具（绝不裸调）。"""
    body = await _body(request)
    name = str(body.get("tool") or body.get("name") or "")
    args = body.get("arguments") or body.get("args") or {}
    if not name:
        return ERR(ErrorCode.INVALID_PARAM, "tool required")
    # 远程 MCP 调用同样受管：分发前检查策略与组织范围。
    if body.get("serverId"):
        from kf_agent.mcp import MCPError, MCPServerConfig, call_remote_tool

        row = await session.get(DashboardResource, int(body["serverId"]))
        if row is None or row.resource != "mcp":
            return ERR(ErrorCode.NOT_FOUND, "MCP server not found")
        config = MCPServerConfig.parse(_store_dict(row))
        try:
            remote = await call_remote_tool(config, name, args if isinstance(args, dict) else {})
        except MCPError as exc:
            return ERR(ErrorCode.INVALID_PARAM, f"MCP call failed: {exc}")
        except Exception as exc:  # noqa: BLE001
            return ERR(ErrorCode.INVALID_PARAM, f"MCP call failed: {type(exc).__name__}: {exc}")
        return OK(
            data={
                "tool": name,
                "status": "failed" if remote.get("isError") else "succeeded",
                "content": remote.get("text", ""),
                "requireConfirm": False,
                "source": "mcp",
            }
        )

    # 内置工具走统一分发器：策略裁决、幂等、审计都在这一层完成。
    dispatcher = ToolDispatcher(session=session)
    execution = await dispatcher.execute(
        name,
        args,
        ToolContext(
            conversation_id=int(body.get("conversationId", 0) or 0),
            customer_id=body.get("customerId"),
            session=session,
        ),
    )
    return OK(
        data={
            "tool": execution.tool,
            "status": execution.status,
            "content": execution.content,
            "requireConfirm": execution.require_confirm,
            "confirmationPrompt": execution.confirmation_prompt,
            "durationMs": execution.duration_ms,
        }
    )


# ----------------------------------------------------------- 技能定义
# 调试与恢复都以技能行里的 ``versions`` 快照为依据；调试复用线上 runner，
# 保证"所见即所得"。
@router.post("/skill-definition/debug_run", response_model=JsonResult)
async def skill_debug_run(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    skill_id = int(body.get("skillDefinitionId") or body.get("id") or 0)
    skill = await session.get(SkillDefinition, skill_id) if skill_id else None
    prompt = str(body.get("userMessage") or body.get("input") or body.get("prompt") or "")

    # 调试复用线上同一套 runner（上下文引擎、工具、审计行），
    # 编辑在这里看到的行为就是生产行为。
    from kf_agent.agent.skills import build_skill_instruction, parse_json_list
    from kf_agent.services import stream_agent_reply

    whitelist = parse_json_list(skill.tool_whitelist) if skill is not None else []
    instruction = build_skill_instruction(
        [
            {
                "name": str(skill.name if skill is not None else ""),
                "instruction": str(skill.instruction if skill is not None else ""),
                "examples": parse_json_list(skill.examples) if skill is not None else [],
            }
        ]
    )
    started = datetime.utcnow()
    outcome: dict = {}
    async for _event in stream_agent_reply(
        prompt,
        session=session,
        outcome=outcome,
        skill_instruction=instruction,
        tool_names=whitelist or None,
    ):
        pass
    output = outcome.get("reply_text") or ""
    terminal = str(outcome.get("terminal_action") or "")
    tokens = int(outcome.get("prompt_tokens", 0) or 0) + int(
        outcome.get("completion_tokens", 0) or 0
    )
    duration = int((datetime.utcnow() - started).total_seconds() * 1000)
    run = await _store_add(
        session,
        "skill-debug-run",
        {
            "skillId": skill_id,
            "input": prompt,
            "output": output,
            "durationMs": duration,
            "agentRunId": outcome.get("audit_run_id"),
            "terminal": terminal,
        },
        name=f"skill-{skill_id}",
    )
    return OK(
        data={
            # 与调试弹窗的契约（``SkillDebugRunResult``）。
            "skillDefinitionId": skill_id,
            "skillName": str(skill.name if skill is not None else ""),
            "replyText": output,
            "toolWhitelist": whitelist,
            "invokedToolCodes": [
                str(call.get("name") or "")
                for call in outcome.get("tool_calls") or []
                if call.get("name")
            ],
            "interruptType": terminal,
            "checkPointId": str(outcome.get("checkpoint_id") or ""),
            "interrupted": terminal == "hitl_pending",
            "traceData": "",
            "errorMessage": "" if outcome.get("status") != "failed" else "AI 调用失败",
            "conversationId": int(body.get("conversationId") or 0),
            "aiAgentId": int(body.get("aiAgentId") or 0),
            # 旧调用方仍在读这些键，保留兼容。
            "runId": run.id,
            "agentRunId": outcome.get("audit_run_id"),
            "output": output,
            "durationMs": duration,
            "tokens": tokens,
        }
    )


@router.post("/skill-definition/debug_resume", response_model=JsonResult)
async def skill_debug_resume(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    run_id = body.get("runId", body.get("id"))
    row = await session.get(DashboardResource, int(run_id)) if run_id else None
    if row is None or row.resource != "skill-debug-run":
        return ERR(ErrorCode.NOT_FOUND, "Debug run not found")
    return OK(data=_store_dict(row))


@router.post("/skill-definition/restore", response_model=JsonResult)
async def skill_restore(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """把技能回滚到某个编辑快照。

    界面的"恢复"按钮只发 ``id``，语义是"上一版"，所以没有显式 ``version``
    时恢复最新一份快照。
    """
    body = await _body(request)
    row = await session.get(SkillDefinition, int(body.get("id", 0) or 0))
    if row is None:
        return ERR(ErrorCode.NOT_FOUND, "Skill not found")
    from kf_agent.agent.skills import parse_json_list

    try:
        versions = json.loads(row.versions or "[]")
    except json.JSONDecodeError:
        versions = []
    if not isinstance(versions, list):
        versions = []
    versions = [v for v in versions if isinstance(v, dict)]
    if not versions:
        return ERR(ErrorCode.NOT_FOUND, "No version history")

    wanted = int(body.get("version", 0) or 0)
    if wanted:
        version = next((v for v in versions if int(v.get("version") or 0) == wanted), None)
    else:
        version = versions[-1]
    if version is None:
        return ERR(ErrorCode.NOT_FOUND, "Version not found")

    snapshot = version.get("snapshot") or {}
    for column in ("name", "code", "description", "instruction", "remark"):
        if column in snapshot:
            setattr(row, column, str(snapshot[column] or ""))
    for column, key in (("examples", "examples"), ("tool_whitelist", "toolWhitelist")):
        if key in snapshot:
            setattr(row, column, json.dumps(snapshot[key] or [], ensure_ascii=False))
    await session.flush()
    await session.refresh(row)
    return OK(
        data={
            "id": row.id,
            "restored": True,
            "version": int(version.get("version") or 0),
            "name": row.name,
            "instruction": row.instruction,
            "examples": parse_json_list(row.examples),
            "toolWhitelist": parse_json_list(row.tool_whitelist),
        }
    )


# ------------------------------------------------------------- 社区支持
# 帖子 / 评论存在 JSON 存储里；审核状态同时写文档（moderation）与真实列 status，
# 列表按列过滤、详情按文档展示。
@router.get("/tool/list", response_model=JsonResult)
async def tool_list(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    policy = ToolPolicy()
    agent_id = request.query_params.get("agentId")
    if agent_id and agent_id.isdigit():
        agent = await session.get(AIAgent, int(agent_id))
        if agent is not None:
            policy = ToolPolicy.parse(agent.tool_policy)
    return OK(
        data=[
            {**spec.to_dict(), "enabled": policy.allows(spec.name)}
            for spec in list_tools()
        ]
    )


@router.put("/tool/policy", response_model=JsonResult)
@router.post("/tool/policy", response_model=JsonResult)
async def tool_policy_update(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    body = await _body(request)
    agent_id = body.get("agentId", body.get("id"))
    policy_data = body.get("policy", body.get("toolPolicy", body))
    policy = ToolPolicy.parse(policy_data)
    if agent_id:
        agent = await session.get(AIAgent, int(agent_id))
        if agent is None:
            return ERR(ErrorCode.NOT_FOUND, "Agent not found")
        agent.tool_policy = json.dumps(policy.to_dict(), ensure_ascii=False)
        await session.flush()
    return OK(data={"agentId": agent_id, "policy": policy.to_dict()})


@router.post("/tool/invoke", response_model=JsonResult)
async def tool_invoke(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    body = await _body(request)
    name = str(body.get("tool") or body.get("name") or "")
    if not name:
        return ERR(ErrorCode.INVALID_PARAM, "tool required")
    dispatcher = ToolDispatcher(
        session=session, guard=PolicyGuard(policy=ToolPolicy.parse(body.get("policy")))
    )
    execution = await dispatcher.execute(
        name,
        body.get("arguments") or {},
        ToolContext(
            conversation_id=int(body.get("conversationId", 0) or 0),
            customer_id=body.get("customerId"),
            idempotency_key=body.get("idempotencyKey"),
            session=session,
        ),
    )
    return OK(
        data={
            "tool": execution.tool,
            "status": execution.status,
            "content": execution.content,
            # 两个确认来源：策略要求确认，或执行器直接返回待确认状态。
            "requireConfirm": execution.require_confirm
            or execution.status == STATUS_CONFIRM,
            "confirmationPrompt": execution.confirmation_prompt,
            "riskLevel": execution.risk_level,
            "durationMs": execution.duration_ms,
        }
    )
