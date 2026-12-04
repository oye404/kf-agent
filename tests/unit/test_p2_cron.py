"""P2-3: scheduled jobs — registry, locking, history, alerts, built-in jobs."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from kf_agent.cron import jobs as builtin_jobs  # noqa: F401 - registers built-ins
from kf_agent.cron import runner
from kf_agent.cron.registry import register_job, registered_jobs
from kf_agent.cron.runner import due_jobs, run_job
from kf_agent.models.cron import CronJobRun
from kf_agent.models.outbox import OutboxRecord


@register_job("test.echo", interval_seconds=60, description="test only")
async def _echo(session):
    return {"ok": True, "rows": 3}


@register_job("test.boom", interval_seconds=60, description="test only")
async def _boom(session):
    raise RuntimeError("handler exploded")


@register_job("test.slow", interval_seconds=60, timeout_seconds=1, description="test only")
async def _slow(session):
    await asyncio.sleep(5)
    return {}


async def test_registry_has_the_two_builtin_jobs():
    names = {job.name for job in registered_jobs()}
    assert {"assignment.timeout_sweep", "outbox.inspection"} <= names
    assert all(job.interval_seconds > 0 for job in registered_jobs())


@pytest.mark.asyncio
async def test_successful_run_is_recorded(db_session):
    result = await run_job(db_session, "test.echo")

    assert result["status"] == "succeeded"
    run = await db_session.get(CronJobRun, result["runId"])
    assert run.status == "succeeded"
    assert run.triggered_by == "scheduler"
    assert run.error == ""
    assert run.ended_at is not None
    assert json.loads(run.output) == {"ok": True, "rows": 3}


@pytest.mark.asyncio
async def test_failure_is_recorded_and_alerted(db_session, monkeypatch):
    alerts: list[str] = []

    async def fake_alert(job, run, error):
        alerts.append(error)

    monkeypatch.setattr(runner, "_alert", fake_alert)

    result = await run_job(db_session, "test.boom")

    assert result["status"] == "failed"
    assert "handler exploded" in result["error"]
    run = await db_session.get(CronJobRun, result["runId"])
    assert run.status == "failed"
    assert "RuntimeError" in run.error
    assert alerts and "handler exploded" in alerts[0]


@pytest.mark.asyncio
async def test_timeout_marks_the_run_failed(db_session, monkeypatch):
    async def fake_alert(job, run, error):
        return None

    monkeypatch.setattr(runner, "_alert", fake_alert)

    result = await run_job(db_session, "test.slow")

    assert result["status"] == "failed"
    assert "timed out" in result["error"]


@pytest.mark.asyncio
async def test_second_replica_skips_when_the_lock_is_taken(db_session, monkeypatch):
    async def no_lock(session, name):
        return False

    monkeypatch.setattr(runner, "_acquire_lock", no_lock)
    result = await run_job(db_session, "test.echo")

    assert result["status"] == "skipped"
    run = await db_session.get(CronJobRun, result["runId"])
    assert run.status == "skipped"
    assert "lock" in json.loads(run.output)["reason"]


@pytest.mark.asyncio
async def test_due_jobs_respect_the_interval(db_session):
    moment = datetime.now(UTC)
    await run_job(db_session, "test.echo", now=moment)
    await db_session.commit()

    soon = await due_jobs(db_session, now=moment + timedelta(seconds=30))
    later = await due_jobs(db_session, now=moment + timedelta(seconds=61))

    assert "test.echo" not in {job.name for job in soon}
    assert "test.echo" in {job.name for job in later}


@pytest.mark.asyncio
async def test_outbox_inspection_reports_backlog(db_session):
    now = datetime.now(UTC)
    db_session.add_all(
        [
            OutboxRecord(
                task_id="cron-dead-1",
                task_type="webhook",
                status=3,
                attempts=5,
                available_at=now - timedelta(minutes=5),
            ),
            OutboxRecord(
                task_id="cron-stuck-1",
                task_type="webhook",
                status=0,
                attempts=0,
                available_at=now - timedelta(hours=2),
            ),
        ]
    )
    await db_session.flush()

    result = await run_job(db_session, "outbox.inspection")

    assert result["status"] == "succeeded"
    assert result["output"]["dead"] == 1
    assert result["output"]["pending"] == 1
    assert result["output"]["stuck"] == 1


@pytest.mark.asyncio
async def test_dashboard_lists_jobs_and_runs_one(create_crud_client):
    client = create_crud_client
    listed = (await client.get("/api/dashboard/cron/job/list")).json()
    assert listed["success"] is True
    names = {job["name"] for job in listed["data"]}
    assert {"assignment.timeout_sweep", "outbox.inspection"} <= names
    assert all("intervalSeconds" in job for job in listed["data"])

    ran = (
        await client.post(
            "/api/dashboard/cron/job/run", json={"job": "outbox.inspection"}
        )
    ).json()
    assert ran["success"] is True
    assert ran["data"]["status"] == "succeeded"

    missing = (
        await client.post("/api/dashboard/cron/job/run", json={"job": "nope"})
    ).json()
    assert missing["success"] is False

    await asyncio.sleep(0.3)
    history = (await client.post("/api/dashboard/cron/run/list", json={"page": 1})).json()
    assert history["data"]["page"]["total"] >= 1
    assert history["data"]["results"][0]["jobName"] == "outbox.inspection"
