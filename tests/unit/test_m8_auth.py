"""Auth API tests: login, profile, token roundtrip."""

from __future__ import annotations

import pytest

from kf_agent.auth import (
    AuthService,
    create_access_token,
    decode_access_token,
    verify_password,
)
from kf_agent.models.user import Role, User, UserRole


def seed_user(session, uid, username, password):
    """Create a user via ORM (all NOT NULL defaults applied)."""
    user = User(
        id=uid, username=username, nickname=username.title(),
        password=password, password_salt="", user_type="employee",
        status=0, avatar="",
    )
    session.add(user)
    return user


class TestPassword:
    def test_plaintext_compat(self):
        assert verify_password("KfAgent@2026", "KfAgent@2026") is True
        assert verify_password("wrong", "KfAgent@2026") is False

    def test_empty_stored(self):
        assert verify_password("x", "") is False


class TestJWT:
    def test_roundtrip(self):
        token = create_access_token({"user_id": 1, "username": "admin"})
        payload = decode_access_token(token)
        assert payload is not None
        assert payload["user_id"] == 1
        assert "exp" in payload

    def test_invalid_token(self):
        assert decode_access_token("not.a.token") is None


@pytest.mark.asyncio
async def test_login_with_seeded_user(db_session):
    """Login returns the frontend AuthSession shape."""
    seed_user(db_session, 1, "admin", "KfAgent@2026")
    db_session.add(Role(id=1, code="super_admin", name="Super Admin"))
    await db_session.flush()
    db_session.add(UserRole(id=1, user_id=1, role_id=1))
    await db_session.flush()

    service = AuthService(db_session)
    session = await service.login("admin", "KfAgent@2026")
    assert session is not None
    assert session["user"]["username"] == "admin"
    assert session["roles"] == ["super_admin"]
    assert session["accessToken"].startswith("eyJ")
    assert "expiresAt" in session
    assert "permissions" in session


@pytest.mark.asyncio
async def test_login_wrong_password(db_session):
    seed_user(db_session, 2, "bob", "secret")
    await db_session.flush()

    service = AuthService(db_session)
    assert await service.login("bob", "wrong") is None
    assert await service.login("nonexistent", "secret") is None


@pytest.mark.asyncio
async def test_get_session_by_token(db_session):
    seed_user(db_session, 3, "carol", "pwd")
    await db_session.flush()

    token = create_access_token({"user_id": 3, "username": "carol"})
    service = AuthService(db_session)
    session = await service.get_session_by_token(token)
    assert session is not None
    assert session["user"]["username"] == "carol"

    bad = await service.get_session_by_token("garbage")
    assert bad is None
