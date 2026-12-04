"""M13: dashboard auth middleware + outbox worker.

The two pieces made the platform undeployable: the dashboard had no guard at
all, and nothing drained the outbox. Both are exercised here against real
PostgreSQL rows and a real ASGI app rather than mocks of the units under test.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from kf_agent.config import settings
from kf_agent.middleware.auth import (
    _is_guarded,
    authenticate,
    extract_token,
)
from kf_agent.models import Base
from kf_agent.models.outbox import OutboxRecord
from kf_agent.models.user import User
from kf_agent.outbox import OutboxWorker
from kf_agent.outbox.handlers import (
    _outbound_target,
    build_handlers,
    handle_channel_push,
)
from kf_agent.schemas.common import ErrorCode, JsonResult


# --------------------------------------------------------------------- helpers
def _test_database_url() -> str:
    """Mirror conftest's resolution: explicit override, else main URL + ``_test``."""
    explicit = os.environ.get("KF_AGENT_TEST_DATABASE_URL", "").strip()
    if explicit:
        return explicit
    base = settings.database_url
    head, sep, dbname = base.rpartition("/")
    return f"{head}{sep}{dbname}_test" if sep else f"{base}_test"


async def _make_factory():
    """Open an async factory on the PostgreSQL test DB and wipe it for isolation."""
    engine = create_async_engine(_test_database_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        await session.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        await session.commit()
    return engine, factory


def _scope(
    path: str,
    *,
    method: str = "GET",
    headers: list[tuple[bytes, bytes]] | None = None,
    query: str = "",
    kind: str = "http",
) -> dict:
    return {
        "type": kind,
        "path": path,
        "method": method,
        "headers": headers or [],
        "query_string": query.encode(),
    }


# ------------------------------------------------------------- token extraction
def test_extract_token_reads_bearer_header():
    scope = _scope("/api/dashboard/x", headers=[(b"authorization", b"Bearer abc.def")])
    assert extract_token(scope) == "abc.def"


def test_extract_token_reads_access_token_query():
    scope = _scope("/api/ws/dashboard", query="accessToken=q-token&x=1")
    assert extract_token(scope) == "q-token"


def test_extract_token_reads_cookie():
    scope = _scope(
        "/api/dashboard/export",
        headers=[(b"cookie", b"theme=dark; accessToken=c-token")],
    )
    assert extract_token(scope) == "c-token"


def test_extract_token_empty_when_absent():
    assert extract_token(_scope("/api/dashboard/x")) == ""


def test_guarded_prefixes_match_whole_segments():
    assert _is_guarded("/api/dashboard/tool/list")
    assert _is_guarded("/api/dashboard")
    assert _is_guarded("/api/ws/dashboard/notification")
    # A lookalike path must not be swallowed by the prefix check.
    assert not _is_guarded("/api/dashboardish/report")
    assert not _is_guarded("/api/support/config")


# ------------------------------------------------------------- authenticate()
@pytest.mark.asyncio
async def test_authenticate_without_token_is_3000(monkeypatch):
    monkeypatch.setattr(settings, "auth_secret_key", "test-secret")
    principal, code, _ = await authenticate("")
    assert principal is None
    assert code == ErrorCode.AUTH_UNAUTHORIZED == 3000


@pytest.mark.asyncio
async def test_authenticate_with_garbage_token_is_3002(monkeypatch):
    monkeypatch.setattr(settings, "auth_secret_key", "test-secret")
    principal, code, _ = await authenticate("not-a-jwt")
    assert principal is None
    assert code == ErrorCode.AUTH_INVALID_TOKEN == 3002


@pytest.mark.asyncio
async def test_authenticate_customer_token_is_3001(monkeypatch):
    """A valid session is not enough — customer tokens must not reach the admin API."""
    import kf_agent.infra.db as db
    from kf_agent.auth import create_access_token

    monkeypatch.setattr(settings, "auth_secret_key", "test-secret")
    engine, factory = await _make_factory()
    async with factory() as session:
        session.add(
            User(
                username="cust1",
                nickname="Customer",
                password="x",
                user_type="customer",
                status=0,
            )
        )
        await session.commit()
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)

    token = create_access_token({"user_id": 1})
    principal, code, message = await authenticate(token)
    assert principal is None
    assert code == ErrorCode.AUTH_FORBIDDEN == 3001
    assert "后台" in message
    await engine.dispose()


@pytest.mark.asyncio
async def test_authenticate_deleted_user_is_3003(monkeypatch):
    import kf_agent.infra.db as db
    from kf_agent.auth import create_access_token

    monkeypatch.setattr(settings, "auth_secret_key", "test-secret")
    engine, factory = await _make_factory()
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)

    token = create_access_token({"user_id": 999})
    principal, code, _ = await authenticate(token)
    assert principal is None
    assert code == ErrorCode.AUTH_INVALID_ACCOUNT == 3003
    await engine.dispose()


@pytest.mark.asyncio
async def test_authenticate_employee_returns_principal(monkeypatch):
    import kf_agent.infra.db as db
    from kf_agent.auth import create_access_token

    monkeypatch.setattr(settings, "auth_secret_key", "test-secret")
    engine, factory = await _make_factory()
    async with factory() as session:
        session.add(
            User(
                username="admin",
                nickname="Admin",
                password="x",
                user_type="employee",
                status=0,
            )
        )
        await session.commit()
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)

    token = create_access_token({"user_id": 1})
    principal, code, _ = await authenticate(token)
    assert code == ErrorCode.OK
    assert principal is not None
    assert principal["username"] == "admin"
    assert principal["userType"] == "employee"
    assert principal["roles"] == []
    await engine.dispose()


# ------------------------------------------------------- middleware integration
async def _client_with_auth(monkeypatch, factory=None, *, enabled: bool = True):
    """A real app with the guard switched back on."""
    from httpx import ASGITransport, AsyncClient

    from kf_agent.main import create_app

    monkeypatch.setattr(settings, "dashboard_auth_enabled", enabled)
    app = create_app()
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_middleware_rejects_with_200_and_error_code(monkeypatch):
    client = await _client_with_auth(monkeypatch)
    async with client:
        response = await client.get("/api/dashboard/__auth_probe__")

    assert response.status_code == 200  # agent-desk answers 200 + errorCode
    body = response.json()
    assert body["success"] is False
    assert body["errorCode"] == 3000
    assert "errorCode" in body and "code" not in body
    # CORS must still be applied to the rejection, otherwise the browser sees a
    # network error instead of the session-expired signal.
    assert response.headers.get("access-control-allow-origin") == "*"


@pytest.mark.asyncio
async def test_middleware_passes_through_with_valid_token(monkeypatch):
    import kf_agent.infra.db as db
    from kf_agent.auth import create_access_token

    monkeypatch.setattr(settings, "auth_secret_key", "test-secret")
    engine, factory = await _make_factory()
    async with factory() as session:
        session.add(
            User(username="admin", nickname="A", password="x", user_type="employee", status=0)
        )
        await session.commit()
    monkeypatch.setattr(db, "get_session_factory", lambda: factory)

    token = create_access_token({"user_id": 1})
    client = await _client_with_auth(monkeypatch)
    async with client:
        # Unknown dashboard path: reaching the router (404) proves the guard let
        # it through, without dragging the CRUD layer into this test.
        response = await client.get(
            "/api/dashboard/__auth_probe__", headers={"Authorization": f"Bearer {token}"}
        )
    assert response.status_code == 404
    await engine.dispose()


@pytest.mark.asyncio
async def test_cors_preflight_is_answered_not_rejected(monkeypatch):
    """Authenticated calls are non-simple requests: a 405 preflight kills the UI."""
    client = await _client_with_auth(monkeypatch)
    async with client:
        response = await client.options(
            "/api/dashboard/tool/list",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "authorization" in response.headers["access-control-allow-headers"].lower()
    assert response.headers["access-control-max-age"] == "600"


@pytest.mark.asyncio
async def test_middleware_ignores_public_routes(monkeypatch):
    client = await _client_with_auth(monkeypatch)
    async with client:
        health = await client.get("/api/health")
        support = await client.get("/api/support/config")
    assert health.status_code == 200
    assert support.status_code == 200
    assert support.json()["success"] is True


@pytest.mark.asyncio
async def test_middleware_can_be_disabled(monkeypatch):
    client = await _client_with_auth(monkeypatch, enabled=False)
    async with client:
        response = await client.get("/api/dashboard/__auth_probe__")
    assert response.status_code == 404  # not 200/auth-error


def test_websocket_handshake_is_guarded(monkeypatch):
    """HTTP-only middleware would leave the realtime channel wide open."""
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from kf_agent.main import create_app

    monkeypatch.setattr(settings, "dashboard_auth_enabled", True)
    with TestClient(create_app()) as client:
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect("/api/ws/dashboard") as ws:
                ws.receive_text()
    assert excinfo.value.code == 4401


def test_login_failure_uses_auth_account_code(monkeypatch):
    """Login errors must carry 3xxx so the client can react to them."""
    result = JsonResult(
        success=False, errorCode=ErrorCode.AUTH_INVALID_ACCOUNT, message="bad"
    )
    payload = result.model_dump()
    assert payload["errorCode"] == 3003
    assert "code" not in payload
    assert result.code == 3003  # internal read-only alias keeps working


# -------------------------------------------------------------- outbox handlers
def test_build_handlers_covers_enqueued_task_types():
    handlers = build_handlers()
    # api/third.py enqueues exactly this type after generating a reply.
    assert "channel.push" in handlers
    assert "mem0.cold_write" in handlers
    assert "ws.notification" in handlers


def test_outbound_target_resolution():
    assert _outbound_target("telegram", {"botToken": "T"}) == (
        "https://api.telegram.org/botT/sendMessage"
    )
    assert _outbound_target("telegram", {}) == ""  # no token, nothing to call
    assert _outbound_target("wecom", {"webhookUrl": "https://qy/api"}) == "https://qy/api"
    assert _outbound_target("custom", {"callbackUrl": "https://c/h"}) == "https://c/h"


@pytest.mark.asyncio
async def test_channel_push_skips_empty_payload():
    assert await handle_channel_push({"provider": "telegram", "text": "  "}) is True


@pytest.mark.asyncio
async def test_channel_push_without_transport_drains(monkeypatch):
    """No outbound config is permanent — retrying it forever would be a leak."""
    import kf_agent.outbox.handlers as handlers_mod

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(handlers_mod, "_session_factory", lambda: lambda: _FakeSession())
    monkeypatch.setattr(handlers_mod, "_load_channel", _fake_load_channel(None))

    assert await handle_channel_push(
        {"provider": "telegram", "text": "hi", "channelId": 1}
    ) is True


def _fake_load_channel(channel):
    async def _loader(session, channel_id, provider):  # noqa: ARG001
        return channel

    return _loader


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


def _fake_httpx(monkeypatch, response: _FakeResponse, calls: list):
    import httpx

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None):
            calls.append({"url": url, "json": json})
            return response

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)


def _channel_stub(config: dict | None = None):
    class _Channel:
        config_json = json.dumps(config or {})

    return _Channel()


@pytest.mark.asyncio
async def test_channel_push_delivers(monkeypatch):
    import kf_agent.outbox.handlers as handlers_mod

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    calls: list = []
    monkeypatch.setattr(handlers_mod, "_session_factory", lambda: lambda: _FakeSession())
    monkeypatch.setattr(
        handlers_mod,
        "_load_channel",
        _fake_load_channel(_channel_stub({"botToken": "TOK"})),
    )
    _fake_httpx(monkeypatch, _FakeResponse(200), calls)

    ok = await handle_channel_push(
        {"provider": "telegram", "text": "礼包已发放", "externalUserId": "42", "channelId": 7}
    )
    assert ok is True
    assert calls[0]["url"].endswith("/botTOK/sendMessage")
    assert calls[0]["json"]["chat_id"] == "42"
    assert calls[0]["json"]["text"] == "礼包已发放"


@pytest.mark.asyncio
async def test_channel_push_retries_on_server_error(monkeypatch):
    import kf_agent.outbox.handlers as handlers_mod

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(handlers_mod, "_session_factory", lambda: lambda: _FakeSession())
    monkeypatch.setattr(
        handlers_mod,
        "_load_channel",
        _fake_load_channel(_channel_stub({"webhookUrl": "https://qy/api"})),
    )
    _fake_httpx(monkeypatch, _FakeResponse(503, "overloaded"), [])

    assert await handle_channel_push({"provider": "wecom", "text": "hi"}) is False


@pytest.mark.asyncio
async def test_channel_push_does_not_retry_on_client_error(monkeypatch):
    import kf_agent.outbox.handlers as handlers_mod

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(handlers_mod, "_session_factory", lambda: lambda: _FakeSession())
    monkeypatch.setattr(
        handlers_mod,
        "_load_channel",
        _fake_load_channel(_channel_stub({"webhookUrl": "https://qy/api"})),
    )
    _fake_httpx(monkeypatch, _FakeResponse(401, "bad token"), [])

    # A bad credential will not fix itself by retrying.
    assert await handle_channel_push({"provider": "wecom", "text": "hi"}) is True


# ------------------------------------------------------------------ drain logic
async def _record(factory, **kwargs):
    async with factory() as session:
        rec = OutboxRecord(
            task_id=kwargs.pop("task_id", "tsk-1"),
            task_type=kwargs.pop("task_type", "channel.push"),
            payload=kwargs.pop("payload", json.dumps({"text": "hi"})),
            status=0,
            attempts=0,
            max_attempts=kwargs.pop("max_attempts", 3),
            available_at=kwargs.pop("available_at", datetime.now(UTC)),
            **kwargs,
        )
        session.add(rec)
        await session.commit()
        return rec.id


@pytest.mark.asyncio
async def test_drain_dead_letters_unknown_task_type():
    engine, factory = await _make_factory()
    record_id = await _record(factory, task_type="nobody.handles.this")
    worker = OutboxWorker(build_handlers())

    async with factory() as session:
        await worker.drain_once(session)
        await session.commit()

    async with factory() as session:
        rec = await session.get(OutboxRecord, record_id)
        assert rec.status == 3
        assert rec.processed_at is not None
        assert "no handler" in rec.last_error
    await engine.dispose()


@pytest.mark.asyncio
async def test_drain_schedules_retry_with_backoff():
    engine, factory = await _make_factory()
    record_id = await _record(factory, task_type="flaky")

    async def _fail(_payload):
        return False

    worker = OutboxWorker({"flaky": _fail})
    async with factory() as session:
        await worker.drain_once(session)
        await session.commit()

    async with factory() as session:
        rec = await session.get(OutboxRecord, record_id)
        assert rec.status == 1  # retry
        assert rec.attempts == 1
        # Driver may hand back naive datetimes; normalise before comparing.
        available_at = rec.available_at
        if available_at.tzinfo is None:
            available_at = available_at.replace(tzinfo=UTC)
        assert available_at > datetime.now(UTC) + timedelta(seconds=1)
    await engine.dispose()


@pytest.mark.asyncio
async def test_drain_records_exception_as_last_error():
    engine, factory = await _make_factory()
    record_id = await _record(factory, task_type="broken")

    async def _boom(_payload):
        raise RuntimeError("upstream exploded")

    worker = OutboxWorker({"broken": _boom})
    async with factory() as session:
        await worker.drain_once(session)
        await session.commit()

    async with factory() as session:
        rec = await session.get(OutboxRecord, record_id)
        assert rec.status == 1
        assert "upstream exploded" in rec.last_error
    await engine.dispose()


@pytest.mark.asyncio
async def test_drain_marks_done_on_success():
    engine, factory = await _make_factory()
    record_id = await _record(factory)
    seen: list = []

    async def _ok(payload):
        seen.append(payload)
        return True

    worker = OutboxWorker({"channel.push": _ok})
    async with factory() as session:
        await worker.drain_once(session)
        await session.commit()

    async with factory() as session:
        rec = await session.get(OutboxRecord, record_id)
        assert rec.status == 2
        assert rec.processed_at is not None
    assert seen == [{"text": "hi"}]
    await engine.dispose()


# --------------------------------------------------------------- worker process
@pytest.mark.asyncio
async def test_worker_run_once_drains_then_returns(monkeypatch):
    import kf_agent.worker as worker_mod

    engine, factory = await _make_factory()

    async def _ok(_payload):
        return True

    monkeypatch.setattr(worker_mod, "get_session_factory", lambda: factory)
    monkeypatch.setattr(worker_mod, "build_handlers", lambda: {"channel.push": _ok})
    record_id = await _record(factory)

    batches = await worker_mod.run(once=True)
    assert batches == 1

    async with factory() as session:
        rec = await session.get(OutboxRecord, record_id)
        assert rec.status == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_worker_stops_when_stop_event_is_set(monkeypatch):
    import kf_agent.worker as worker_mod

    engine, factory = await _make_factory()
    monkeypatch.setattr(worker_mod, "get_session_factory", lambda: factory)
    monkeypatch.setattr(worker_mod, "build_handlers", lambda: {})

    stop = asyncio.Event()
    stop.set()  # already asked to stop → must not block on the interval
    batches = await asyncio.wait_for(
        worker_mod.run(interval=30.0, stop=stop), timeout=5
    )
    assert batches == 0
    await engine.dispose()
