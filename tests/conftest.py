"""Pytest fixtures: real PostgreSQL test database for repository/API tests.

Why PostgreSQL instead of an in-memory database: production runs PostgreSQL, and
the codebase relies on PostgreSQL-specific behaviour (BigInteger identity PKs,
row-level locking with ``FOR UPDATE SKIP LOCKED``, JSONB document filters).
Testing against the real engine means tests exercise the same SQL production runs.

The test database is resolved in this order:
1. ``KF_AGENT_TEST_DATABASE_URL`` (explicit override).
2. The main ``KF_AGENT_DATABASE_URL`` with ``_test`` appended to the database
   name (``kf_agent`` -> ``kf_agent_test``).

SAFETY: the resolved database name MUST contain "test". This guard exists so a
misconfigured environment can never truncate the production database.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from kf_agent.config import settings
from kf_agent.models import Base


def _resolve_test_url() -> str:
    """Return the PostgreSQL URL used by tests, with a hard safety guard."""
    explicit = os.environ.get("KF_AGENT_TEST_DATABASE_URL", "").strip()
    if explicit:
        url = explicit
    else:
        base = settings.database_url
        head, sep, dbname = base.rpartition("/")
        url = f"{head}{sep}{dbname}_test" if sep else f"{base}_test"

    # Refuse to run against anything that is not clearly a test database.
    dbname = url.rpartition("/")[2].split("?")[0]
    if "test" not in dbname.lower():
        raise RuntimeError(
            f"Refusing to run tests against non-test database '{dbname}'. "
            "Set KF_AGENT_TEST_DATABASE_URL to a dedicated test database."
        )
    return url


TEST_DATABASE_URL = _resolve_test_url()
# Synchronous mirror of the same database, used to manage the schema.
TEST_DATABASE_SYNC_URL = TEST_DATABASE_URL.replace("+asyncpg", "+psycopg2")

# One shared sync engine for schema setup and per-test truncation. Creating a
# new engine per test leaked pooled connections until PostgreSQL hit
# max_connections, which surfaced as flaky "relation does not exist" errors.
_sync_engine = create_engine(TEST_DATABASE_SYNC_URL)


def _truncate_all() -> None:
    """Wipe every table and reset identity sequences."""
    names = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with _sync_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


@pytest.fixture(scope="session", autouse=True)
def _pg_schema():
    """Create the schema once for the whole test run.

    Leftover connections (a crashed run, an idle pool) hold locks that make
    ``DROP TABLE`` fail or partially apply, which then surfaces as
    "relation ... does not exist" in later tests. Terminating every other
    session on the test database before rebuilding avoids that flakiness.
    """
    admin = create_engine(TEST_DATABASE_SYNC_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        )
    admin.dispose()

    Base.metadata.drop_all(_sync_engine)
    Base.metadata.create_all(_sync_engine)
    yield
    _sync_engine.dispose()


@pytest.fixture(autouse=True)
def disable_dashboard_auth(monkeypatch):
    """Most API tests drive the dashboard surface without a login round-trip.

    The guard has its own dedicated tests in ``test_m13_auth_worker.py`` which
    flip this back on; everywhere else it would just add noise.
    """
    monkeypatch.setattr(settings, "dashboard_auth_enabled", False, raising=False)
    yield


@pytest.fixture
async def db_session(_pg_schema):
    """Yield an async session backed by the PostgreSQL test database."""
    _truncate_all()
    engine = create_async_engine(TEST_DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def create_crud_client(_pg_schema):
    """Yield an httpx AsyncClient wired to the app with the PostgreSQL test DB."""
    from httpx import ASGITransport, AsyncClient

    from kf_agent.infra.db import get_db
    from kf_agent.main import create_app

    # Isolate each test: wipe data before the app starts handling requests.
    _truncate_all()

    engine = create_async_engine(TEST_DATABASE_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        # Exposed so tests can seed rows the HTTP surface does not create
        # (agent runs, steps, tool calls, interrupts).
        client.test_factory = factory  # type: ignore[attr-defined]
        yield client

    await engine.dispose()


VISITOR_TEST_CUSTOMER_ID = 7777


@pytest.fixture
def customer_token_factory():
    """Mint a signed customer-domain JWT for visitor-endpoint tests.

    The backend validates visitor tokens on /api/message and /api/conversation
    since 2026-11; tests sign their own tokens with the same secret instead of
    doing a real session_exchange round-trip.
    """
    from datetime import UTC, datetime, timedelta

    from jose import jwt

    def _make(
        customer_id: int = VISITOR_TEST_CUSTOMER_ID, channel_db_id: int = 0
    ) -> str:
        return jwt.encode(
            {
                "sub": str(customer_id),
                "customer_id": customer_id,
                "channel_db_id": channel_db_id,
                "external_id": f"test-{customer_id}",
                "type": "customer",
                "exp": datetime.now(UTC) + timedelta(hours=1),
            },
            settings.customer_session_secret,
            algorithm="HS256",
        )

    return _make


@pytest.fixture
def visitor_auth_headers(customer_token_factory):
    """Default Authorization header speaking as the shared test customer."""
    return {
        "Authorization": f"Bearer {customer_token_factory(VISITOR_TEST_CUSTOMER_ID)}"
    }
