"""Ticket contract: server-owned ``ticketNo``, the three real statuses, tags.

``CreateTicketPayload`` carries no ``ticketNo`` and ``t_ticket.ticket_no`` is NOT
NULL, so every create from the UI failed. The status column was written with a
different vocabulary (``processing`` / ``resolved`` / ``closed``) than the board
filters on (``pending`` / ``in_progress`` / ``done``), and ``tagIds`` was dropped
because tags live in a side store.
"""

from __future__ import annotations

import pytest


async def _create(client, **body) -> dict:
    payload = {"title": "礼包未到账", "description": "客户反馈"}
    payload.update(body)
    return (
        await client.post("/api/dashboard/ticket/create", json=payload)
    ).json()


@pytest.mark.asyncio
async def test_ticket_create_mints_the_number_and_defaults_to_pending(create_crud_client):
    client = create_crud_client
    body = await _create(client)
    assert body["success"] is True, body
    ticket = body["data"]
    assert ticket["ticketNo"].startswith("T")
    assert ticket["status"] == "pending"
    assert ticket["source"] == "manual"
    assert ticket["createUserId"] or ticket["createUserName"] == ""


@pytest.mark.asyncio
async def test_ticket_create_keeps_its_tags(create_crud_client):
    client = create_crud_client
    tag = (
        await client.post("/api/dashboard/tag/create", json={"name": "退款", "status": 0})
    ).json()["data"]
    ticket = (await _create(client, tagIds=[tag["id"]]))["data"]

    listed = (
        await client.get("/api/dashboard/ticket/list", params={"limit": 20})
    ).json()["data"]["results"]
    row = next(item for item in listed if item["id"] == ticket["id"])
    assert [item["id"] for item in row["tags"]] == [tag["id"]]
    assert row["tags"][0]["name"] == "退款"


@pytest.mark.asyncio
async def test_ticket_status_uses_the_board_vocabulary(create_crud_client):
    client = create_crud_client
    ticket = (await _create(client))["data"]

    started = (
        await client.post(
            "/api/dashboard/ticket/change_status",
            json={"id": ticket["id"], "status": "processing"},
        )
    ).json()["data"]
    assert started["status"] == "in_progress"

    listed = (
        await client.get(
            "/api/dashboard/ticket/list", params={"status": "in_progress", "limit": 20}
        )
    ).json()["data"]["results"]
    assert [item["id"] for item in listed] == [ticket["id"]]

    finished = (
        await client.post(
            "/api/dashboard/ticket/change_status",
            json={"id": ticket["id"], "status": "done"},
        )
    ).json()["data"]
    assert finished["status"] == "done"
    detail = (await client.get(f"/api/dashboard/ticket/{ticket['id']}")).json()["data"]
    assert detail["ticket"]["handledAt"]
    assert detail["progresses"] == []


@pytest.mark.asyncio
async def test_ticket_summary_counts_normalized_statuses(create_crud_client):
    client = create_crud_client
    await _create(client)
    second = (await _create(client, title="第二个"))["data"]
    await client.post(
        "/api/dashboard/ticket/change_status", json={"id": second["id"], "status": "in_progress"}
    )

    summary = (await client.get("/api/dashboard/ticket/summary")).json()["data"]
    assert summary["all"] == 2
    assert summary["pending"] == 1
    assert summary["inProgress"] == 1
    assert summary["done"] == 0
    assert summary["unassigned"] == 2


@pytest.mark.asyncio
async def test_ticket_assign_moves_pending_into_progress(create_crud_client):
    client = create_crud_client
    ticket = (await _create(client))["data"]
    assigned = (
        await client.post(
            "/api/dashboard/ticket/assign", json={"id": ticket["id"], "assigneeId": 7}
        )
    ).json()["data"]
    assert assigned["status"] == "in_progress"
    assert assigned["assigneeId"] == 7
