"""M25: customer identity merge (P1-9)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from kf_agent.models.conversation import Conversation
from kf_agent.models.customer import Customer, CustomerContact
from kf_agent.models.order import Order
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket
from kf_agent.repositories.conversation_repo import find_or_create_customer
from kf_agent.services.customer_identity import bind_identity, merge_customers, resolve_customer


def customer(**kwargs):
    base = dict(name="访客", external_id="", channel_id=0, primary_mobile="", primary_email="")
    base.update(kwargs)
    return Customer(**base)


@pytest.mark.asyncio
async def test_merge_moves_business_rows_and_aliases_source(db_session):
    source = customer(external_id="web-1", name="网页访客")
    target = customer(external_id="wx-1", name="张三", primary_mobile="13800000000")
    db_session.add_all([source, target])
    await db_session.flush()

    conv = Conversation(customer_id=source.id, customer_name="网页访客")
    order = Order(order_no="SO-1", customer_id=source.id)
    ticket = Ticket(ticket_no="T-1", title="礼包未到账", customer_id=source.id)
    contact = CustomerContact(customer_id=source.id, contact_type="mobile", contact_value="139")
    db_session.add_all([conv, order, ticket, contact])
    await db_session.flush()

    result = await merge_customers(db_session, source_id=source.id, target_id=target.id)
    assert result["merged"] is True
    assert result["targetId"] == target.id
    assert result["moved"]["t_conversation"] == 1
    assert result["moved"]["t_order"] == 1
    assert result["moved"]["t_ticket"] == 1
    assert result["moved"]["t_customer_contact"] == 1

    for model, row_id in ((Conversation, conv.id), (Order, order.id), (Ticket, ticket.id)):
        row = await db_session.get(model, row_id)
        assert row.customer_id == target.id

    refreshed = await db_session.get(Customer, source.id)
    assert refreshed.merged_into_id == target.id
    assert refreshed.status == 1

    log = (
        await db_session.execute(
            select(DashboardResource).where(DashboardResource.resource == "customer-merge")
        )
    ).scalar_one()
    assert json.loads(log.payload)["targetId"] == target.id


@pytest.mark.asyncio
async def test_merge_is_idempotent(db_session):
    source = customer(external_id="a")
    target = customer(external_id="b")
    db_session.add_all([source, target])
    await db_session.flush()

    first = await merge_customers(db_session, source_id=source.id, target_id=target.id)
    second = await merge_customers(db_session, source_id=source.id, target_id=target.id)
    assert first["merged"] is True
    assert second["merged"] is False
    assert second["reason"] == "already_merged"

    logs = (
        await db_session.execute(
            select(DashboardResource).where(DashboardResource.resource == "customer-merge")
        )
    ).scalars().all()
    assert len(logs) == 1


@pytest.mark.asyncio
async def test_merge_into_alias_resolves_canonical(db_session):
    a, b, c = customer(external_id="a"), customer(external_id="b"), customer(external_id="c")
    db_session.add_all([a, b, c])
    await db_session.flush()

    await merge_customers(db_session, source_id=a.id, target_id=b.id)
    result = await merge_customers(db_session, source_id=c.id, target_id=a.id)
    assert result["targetId"] == b.id
    assert await resolve_customer(db_session, a.id) == b.id
    assert await resolve_customer(db_session, c.id) == b.id


@pytest.mark.asyncio
async def test_merge_missing_customer_raises(db_session):
    with pytest.raises(LookupError):
        await merge_customers(db_session, source_id=999, target_id=1000)


@pytest.mark.asyncio
async def test_bind_identity_merges_when_phone_exists(db_session):
    existing = customer(external_id="x", primary_mobile="13800000000", name="老客户")
    visitor = customer(external_id="y", name="网页访客")
    db_session.add_all([existing, visitor])
    await db_session.flush()

    result = await bind_identity(db_session, customer_id=visitor.id, mobile="13800000000")
    assert result["merged"] is True
    assert result["targetId"] == existing.id
    refreshed = await db_session.get(Customer, visitor.id)
    assert refreshed.merged_into_id == existing.id


@pytest.mark.asyncio
async def test_bind_identity_sets_phone_when_new(db_session):
    visitor = customer(external_id="z")
    db_session.add(visitor)
    await db_session.flush()

    result = await bind_identity(db_session, customer_id=visitor.id, mobile="13700000000")
    assert result["merged"] is False
    assert (await db_session.get(Customer, visitor.id)).primary_mobile == "13700000000"


@pytest.mark.asyncio
async def test_bind_identity_requires_identifier(db_session):
    visitor = customer(external_id="z2")
    db_session.add(visitor)
    await db_session.flush()
    with pytest.raises(ValueError):
        await bind_identity(db_session, customer_id=visitor.id)


@pytest.mark.asyncio
async def test_channel_lookup_follows_merged_alias(db_session):
    source = customer(external_id="web-guest", name="网页访客")
    target = customer(external_id="wx-1", name="张三")
    db_session.add_all([source, target])
    await db_session.flush()
    await merge_customers(db_session, source_id=source.id, target_id=target.id)

    # Same external id sends again: must land on the canonical customer.
    found = await find_or_create_customer(
        db_session, channel_id="web", external_id="web-guest"
    )
    assert found.id == target.id
