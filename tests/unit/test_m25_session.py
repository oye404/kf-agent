"""M25: login sessions (P0-4) — logout/revoke must invalidate the token."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from kf_agent.auth import AuthService, decode_access_token
from kf_agent.models.user import LoginCredentialLog, LoginSession, Role, User, UserRole


def seed_user(session, uid=1, username="admin", password="KfAgent@2026"):
    session.add(
        User(
            id=uid,
            username=username,
            nickname=username.title(),
            password=password,
            password_salt="",
            user_type="employee",
            status=0,
            avatar="",
        )
    )
    session.add(Role(id=1, code="super_admin", name="Super Admin"))
    session.add(UserRole(id=1, user_id=uid, role_id=1))


async def login(session, **kwargs):
    seed_user(session)
    await session.flush()
    result = await AuthService(session).login("admin", "KfAgent@2026", **kwargs)
    assert result is not None
    return result


@pytest.mark.asyncio
async def test_login_creates_session_row(db_session):
    session = await login(db_session, ip="10.0.0.7", user_agent="pytest/1.0")
    sid = session.get("sessionKey")
    assert sid
    assert decode_access_token(session["accessToken"])["sid"] == sid

    row = (
        await db_session.execute(select(LoginSession).where(LoginSession.session_key == sid))
    ).scalar_one()
    assert row.user_id == 1
    assert row.status == 0
    assert row.login_ip == "10.0.0.7"
    assert row.user_agent == "pytest/1.0"
    assert row.expires_at is not None


@pytest.mark.asyncio
async def test_failed_login_is_logged(db_session):
    seed_user(db_session)
    await db_session.flush()
    assert await AuthService(db_session).login("admin", "wrong", ip="1.2.3.4") is None

    rows = (
        await db_session.execute(
            select(LoginCredentialLog).where(LoginCredentialLog.action == "login")
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].success == 0
    assert rows[0].login_ip == "1.2.3.4"
    assert rows[0].username == "admin"


@pytest.mark.asyncio
async def test_logout_invalidates_token(db_session):
    session = await login(db_session)
    service = AuthService(db_session)
    assert await service.get_session_by_token(session["accessToken"]) is not None

    assert await service.logout(session["sessionKey"]) is True
    assert await service.session_active(session["sessionKey"]) is False
    # Same token, now rejected: the JWT is still valid cryptographically.
    assert await service.get_session_by_token(session["accessToken"]) is None


@pytest.mark.asyncio
async def test_revoke_session_marks_revoked(db_session):
    session = await login(db_session)
    service = AuthService(db_session)
    assert await service.revoke_session(session["sessionKey"], actor_id=42) is True
    assert await service.revoke_session(session["sessionKey"]) is False  # idempotent

    row = (
        await db_session.execute(
            select(LoginSession).where(LoginSession.session_key == session["sessionKey"])
        )
    ).scalar_one()
    assert row.status == 2
    assert row.revoked_by == 42
    assert row.revoked_at is not None


@pytest.mark.asyncio
async def test_revoke_all_sessions_for_user(db_session):
    seed_user(db_session)
    await db_session.flush()
    service = AuthService(db_session)
    first = await service.login("admin", "KfAgent@2026")
    second = await service.login("admin", "KfAgent@2026")
    assert first["sessionKey"] != second["sessionKey"]

    assert await service.revoke_sessions_for_user(1, actor_id=9) == 2
    assert await service.get_session_by_token(first["accessToken"]) is None
    assert await service.get_session_by_token(second["accessToken"]) is None


@pytest.mark.asyncio
async def test_token_without_sid_stays_compatible(db_session):
    """Legacy tokens (issued before sessions existed) keep working."""
    from kf_agent.auth import create_access_token

    seed_user(db_session)
    await db_session.flush()
    legacy = create_access_token({"user_id": 1, "username": "admin", "roles": ["super_admin"]})
    session = await AuthService(db_session).get_session_by_token(legacy)
    assert session is not None
