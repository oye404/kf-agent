"""M25: team assignment, schedules and offline fallback (P1-4)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from kf_agent.domain.conversation_status import ConversationStatus
from kf_agent.models.conversation import Conversation, ConversationEventLog, ConversationTag
from kf_agent.models.message import Message
from kf_agent.models.organization import AgentProfile, AgentTeam, AgentTeamSchedule
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.user import User
from kf_agent.services.assignment import (
    assign_conversation,
    handle_ai_handoff,
    load_config,
    preview_candidates,
    save_config,
    sweep_assignment_timeouts,
)

AT = datetime(2026, 11, 18, 10, 0)


async def _user(session, username: str, status: int = 0) -> User:
    row = User(username=username, nickname=username.title(), password="x", status=status)
    session.add(row)
    await session.flush()
    return row


async def _seat(
    session,
    user: User,
    *,
    team: AgentTeam | None = None,
    skills: str = "",
    max_concurrent: int = 5,
    auto: bool = True,
    service_status: int = 0,
) -> AgentProfile:
    profile = AgentProfile(
        user_id=user.id,
        team_id=team.id if team else 0,
        display_name=user.nickname,
        skill_ids=skills,
        max_concurrent_count=max_concurrent,
        auto_assign_enabled=auto,
        service_status=service_status,
    )
    session.add(profile)
    await session.flush()
    return profile


async def _team(session, name: str = "售后一组", leader: int = 0) -> AgentTeam:
    team = AgentTeam(name=name, leader_user_id=leader)
    session.add(team)
    await session.flush()
    return team


async def _conversation(session, *, team: AgentTeam | None = None, **kwargs) -> Conversation:
    values = {
        "customer_name": "访客",
        "status": ConversationStatus.AI_SERVING,
        "service_mode": 3,
        "current_team_id": team.id if team else 0,
    }
    values.update(kwargs)
    conv = Conversation(**values)
    session.add(conv)
    await session.flush()
    return conv


def _notification_recipients(rows: list[DashboardResource]) -> list[int]:
    return [int(json.loads(r.payload)["recipientUserId"]) for r in rows]


# --------------------------------------------------------------- strategies
@pytest.mark.asyncio
async def test_round_robin_rotates_between_seats(db_session):
    team = await _team(db_session)
    a, b = await _user(db_session, "alice"), await _user(db_session, "bob")
    await _seat(db_session, a, team=team)
    await _seat(db_session, b, team=team)
    await save_config(db_session, {"strategy": "round_robin"})

    first = await _conversation(db_session, team=team)
    second = await _conversation(db_session, team=team)
    third = await _conversation(db_session, team=team)

    r1 = await assign_conversation(db_session, first, at=AT)
    r2 = await assign_conversation(db_session, second, at=AT)
    r3 = await assign_conversation(db_session, third, at=AT)
    assert [r1["assigneeId"], r2["assigneeId"], r3["assigneeId"]] == [a.id, b.id, a.id]
    assert r1["strategy"] == "round_robin"


@pytest.mark.asyncio
async def test_least_active_prefers_the_idle_seat(db_session):
    team = await _team(db_session)
    busy, idle = await _user(db_session, "busy"), await _user(db_session, "idle")
    await _seat(db_session, busy, team=team)
    await _seat(db_session, idle, team=team)
    await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=busy.id,
    )
    await save_config(db_session, {"strategy": "least_active"})

    conv = await _conversation(db_session, team=team)
    result = await assign_conversation(db_session, conv, at=AT)
    assert result["assigneeId"] == idle.id


@pytest.mark.asyncio
async def test_skill_strategy_matches_conversation_tags(db_session):
    team = await _team(db_session)
    refund = await _user(db_session, "refund")
    generic = await _user(db_session, "generic")
    await _seat(db_session, refund, team=team, skills="5,6")
    await _seat(db_session, generic, team=team, skills="7")
    await save_config(db_session, {"strategy": "skill"})

    conv = await _conversation(db_session, team=team)
    db_session.add(ConversationTag(conversation_id=conv.id, tag_id=5))
    await db_session.flush()

    result = await assign_conversation(db_session, conv, at=AT)
    assert result["assigneeId"] == refund.id
    event = (
        await db_session.execute(
            select(ConversationEventLog).where(
                ConversationEventLog.conversation_id == conv.id,
                ConversationEventLog.event_type == "assigned",
            )
        )
    ).scalar_one()
    assert json.loads(event.payload)["strategy"] == "skill"


@pytest.mark.asyncio
async def test_skill_strategy_falls_back_to_least_active_without_a_match(db_session):
    team = await _team(db_session)
    a, b = await _user(db_session, "a"), await _user(db_session, "b")
    await _seat(db_session, a, team=team, skills="9")
    await _seat(db_session, b, team=team, skills="8")
    await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=a.id,
    )
    await save_config(db_session, {"strategy": "skill"})
    conv = await _conversation(db_session, team=team)
    db_session.add(ConversationTag(conversation_id=conv.id, tag_id=5))
    await db_session.flush()

    result = await assign_conversation(db_session, conv, at=AT)
    assert result["assigneeId"] == b.id


@pytest.mark.asyncio
async def test_capacity_and_opt_out_are_respected(db_session):
    team = await _team(db_session)
    full, opted_out, free = (
        await _user(db_session, "full"),
        await _user(db_session, "optout"),
        await _user(db_session, "free"),
    )
    await _seat(db_session, full, team=team, max_concurrent=1)
    await _seat(db_session, opted_out, team=team, auto=False)
    await _seat(db_session, free, team=team)
    await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=full.id,
    )
    await save_config(db_session, {"strategy": "least_active"})

    conv = await _conversation(db_session, team=team)
    result = await assign_conversation(db_session, conv, at=AT)
    assert result["assigneeId"] == free.id


# ------------------------------------------------------------------- duty
@pytest.mark.asyncio
async def test_on_duty_seat_is_assigned_inside_window(db_session):
    team = await _team(db_session)
    user = await _user(db_session, "day")
    await _seat(db_session, user, team=team)
    db_session.add(
        AgentTeamSchedule(
            team_id=team.id,
            start_at=AT - timedelta(hours=1),
            end_at=AT + timedelta(hours=1),
        )
    )
    await db_session.flush()

    conv = await _conversation(db_session, team=team)
    result = await assign_conversation(db_session, conv, at=AT)
    assert result["assigneeId"] == user.id


@pytest.mark.asyncio
async def test_off_duty_falls_back_to_queue_with_notification(db_session):
    leader = await _user(db_session, "leader")
    team = await _team(db_session, leader=leader.id)
    user = await _user(db_session, "night")
    await _seat(db_session, user, team=team)
    db_session.add(
        AgentTeamSchedule(
            team_id=team.id,
            start_at=AT.replace(hour=9),
            end_at=AT.replace(hour=18),
        )
    )
    await db_session.flush()
    await save_config(db_session, {"fallbackMode": "queue"})

    conv = await _conversation(db_session, team=team)
    result = await assign_conversation(db_session, conv, at=AT.replace(hour=22))

    assert result["assigned"] is False
    assert result["fallback"] == "queue"
    assert conv.current_assignee_id is None
    assert conv.status == ConversationStatus.PENDING
    event = (
        await db_session.execute(
            select(ConversationEventLog).where(
                ConversationEventLog.conversation_id == conv.id
            )
        )
    ).scalars().all()
    types = {row.event_type for row in event}
    assert "handoff_queued" in types

    notifications = (
        await db_session.execute(
            select(DashboardResource).where(DashboardResource.resource == "notification")
        )
    ).scalars().all()
    assert leader.id in _notification_recipients(notifications)


@pytest.mark.asyncio
async def test_off_duty_ticket_fallback_creates_a_ticket(db_session):
    from kf_agent.models.ticket import Ticket

    team = await _team(db_session)
    user = await _user(db_session, "night")
    await _seat(db_session, user, team=team)
    db_session.add(
        AgentTeamSchedule(team_id=team.id, start_at=AT.replace(hour=9), end_at=AT.replace(hour=18))
    )
    await db_session.flush()
    await save_config(db_session, {"fallbackMode": "ticket", "fallbackMessage": "明日处理"})

    conv = await _conversation(db_session, team=team, last_message_summary="礼包未到账")
    result = await assign_conversation(db_session, conv, at=AT.replace(hour=22))
    assert result["fallback"] == "ticket"
    ticket = (await db_session.execute(select(Ticket))).scalars().one()
    assert ticket.conversation_id == conv.id
    assert result["ticketId"] == ticket.id


@pytest.mark.asyncio
async def test_team_without_schedule_is_always_available(db_session):
    team = await _team(db_session)
    user = await _user(db_session, "any")
    await _seat(db_session, user, team=team)
    conv = await _conversation(db_session, team=team)
    result = await assign_conversation(db_session, conv, at=AT.replace(hour=3))
    assert result["assigneeId"] == user.id


@pytest.mark.asyncio
async def test_manual_assignment_bypasses_duty_and_capacity(db_session):
    team = await _team(db_session)
    user = await _user(db_session, "manual")
    await _seat(db_session, user, team=team, max_concurrent=1)
    await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=user.id,
    )
    db_session.add(
        AgentTeamSchedule(team_id=team.id, start_at=AT.replace(hour=9), end_at=AT.replace(hour=18))
    )
    await db_session.flush()

    conv = await _conversation(db_session, team=team)
    result = await assign_conversation(
        db_session, conv, assignee_id=user.id, actor_id=1, at=AT.replace(hour=23)
    )
    assert result["assigneeId"] == user.id
    assert result["strategy"] == "manual"


# ------------------------------------------------------------- AI handoff
@pytest.mark.asyncio
async def test_ai_handoff_switches_to_human_and_dispatches(db_session):
    team = await _team(db_session)
    user = await _user(db_session, "human")
    await _seat(db_session, user, team=team)

    conv = await _conversation(db_session, team=team)
    result = await handle_ai_handoff(db_session, conv, reason="customer_upset", at=AT)

    assert conv.service_mode == 2
    assert conv.handoff_reason == "customer_upset"
    assert result["assigneeId"] == user.id
    event = (
        await db_session.execute(
            select(ConversationEventLog).where(
                ConversationEventLog.conversation_id == conv.id,
                ConversationEventLog.event_type == "handoff",
            )
        )
    ).scalar_one()
    assert json.loads(event.payload)["source"] == "ai"


# ---------------------------------------------------------------- reclaim
@pytest.mark.asyncio
async def test_sweep_reclaims_unanswered_assignment(db_session):
    team = await _team(db_session)
    first, second = await _user(db_session, "first"), await _user(db_session, "second")
    await _seat(db_session, first, team=team)
    await _seat(db_session, second, team=team)
    await save_config(db_session, {"strategy": "least_active", "timeoutSeconds": 60})

    conv = await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=first.id,
        handoff_at=AT - timedelta(minutes=5),
    )
    result = await sweep_assignment_timeouts(db_session, now=AT)

    assert result["reclaimed"] == 1
    assert conv.current_assignee_id == second.id
    events = (
        await db_session.execute(
            select(ConversationEventLog.event_type).where(
                ConversationEventLog.conversation_id == conv.id
            )
        )
    ).scalars().all()
    assert "assignment_timeout" in events
    assert "assigned" in events


@pytest.mark.asyncio
async def test_sweep_skips_conversations_the_agent_answered(db_session):
    team = await _team(db_session)
    agent = await _user(db_session, "agent")
    await _seat(db_session, agent, team=team)
    await save_config(db_session, {"timeoutSeconds": 60})

    conv = await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=agent.id,
        handoff_at=AT - timedelta(minutes=5),
    )
    db_session.add(
        Message(
            conversation_id=conv.id,
            client_msg_id="m1",
            sender_type="agent",
            content="我来处理",
            created_at=AT - timedelta(minutes=4),
        )
    )
    await db_session.flush()

    result = await sweep_assignment_timeouts(db_session, now=AT)
    assert result["reclaimed"] == 0
    assert conv.current_assignee_id == agent.id


@pytest.mark.asyncio
async def test_sweep_queues_after_max_reassign(db_session):
    team = await _team(db_session)
    agent = await _user(db_session, "lonely")
    await _seat(db_session, agent, team=team)
    await save_config(db_session, {"timeoutSeconds": 60, "maxReassign": 0})

    conv = await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=agent.id,
        handoff_at=AT - timedelta(minutes=5),
    )
    result = await sweep_assignment_timeouts(db_session, now=AT)
    assert result["queued"] == 1
    assert conv.current_assignee_id is None
    assert conv.status == ConversationStatus.PENDING


# ----------------------------------------------------------------- config
@pytest.mark.asyncio
async def test_config_roundtrip_and_aliases(db_session):
    config = await save_config(
        db_session,
        {
            "strategy": "轮询",
            "fallbackMode": "留言",
            "timeoutSeconds": 90,
            "maxReassign": 3,
            "enabled": False,
        },
    )
    assert config.strategy == "round_robin"
    assert config.fallback_mode == "leave_message"
    assert config.enabled is False
    reloaded = await load_config(db_session)
    assert reloaded.timeout_seconds == 90
    assert reloaded.max_reassign == 3

    rows = (
        await db_session.execute(
            select(DashboardResource).where(DashboardResource.resource == "assignment-config")
        )
    ).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_preview_candidates_is_ranked(db_session):
    team = await _team(db_session)
    busy, free = await _user(db_session, "busy"), await _user(db_session, "free")
    await _seat(db_session, busy, team=team)
    await _seat(db_session, free, team=team)
    await _conversation(
        db_session,
        team=team,
        status=ConversationStatus.ACTIVE,
        service_mode=2,
        current_assignee_id=busy.id,
    )
    conv = await _conversation(db_session, team=team)
    rows = await preview_candidates(db_session, conv, at=AT)
    assert [row["userId"] for row in rows] == [free.id, busy.id]


# ------------------------------------------------------------- CRUD surface
@pytest.mark.asyncio
async def test_team_is_table_backed(create_crud_client):
    client = create_crud_client

    async def post(path: str, body: dict):
        response = await client.post(f"/api/dashboard{path}", json=body)
        return response.json()

    user = (
        await post(
            "/user/create",
            {
                "username": "wen",
                "nickname": "Wen",
                "password": "Secret123!",
                "userType": "employee",
            },
        )
    )["data"]
    user_id = user.get("id") or user.get("userId")
    team = (await post("/agent-team/create", {"name": "夜间组", "leaderUserId": user_id}))["data"]

    profile = (
        await post(
            "/agent/create",
            {
                "userId": user_id,
                "teamId": team["id"],
                "agentCode": "A2001",
                "displayName": "Wen",
                "serviceStatus": 0,
                "maxConcurrentCount": 3,
                "autoAssignEnabled": True,
                "skillIds": "5,6",
            },
        )
    )["data"]
    assert profile["skillIds"] == "5,6"

    teams = (await client.get("/api/dashboard/agent-team/list")).json()["data"]["results"]
    assert teams[0]["memberCount"] == 1
    assert teams[0]["leaderUsername"] == "wen"


@pytest.mark.asyncio
async def test_dispatch_writes_an_aware_handoff_timestamp(create_crud_client):
    """A naive ``utcnow()`` was stored as local wall time in ``timestamptz``,
    which made every fresh dispatch look hours stale to the timeout sweeper."""
    client = create_crud_client
    async with client.test_factory() as session:
        conv = Conversation(customer_name="时区", status=ConversationStatus.AI_SERVING)
        session.add(conv)
        await session.commit()
        conv_id = conv.id

    response = (await client.post(
        "/api/dashboard/conversation/dispatch", json={"id": conv_id, "reason": "tz"}
    )).json()
    assert response["success"] is True, response
    assert response["data"]["handoffAt"].endswith("+00:00")
