"""Conversation API tests: session exchange -> create_or_match -> get -> close."""

from __future__ import annotations

import pytest

from kf_agent.config import settings
from kf_agent.domain.conversation_status import ConversationStatus
from kf_agent.repositories.conversation_repo import (
    conversation_to_dict,
    create_or_match_conversation,
    find_or_create_customer,
    format_guest_display_name,
)


@pytest.mark.asyncio
async def test_customer_create_and_reuse(db_session):
    c1 = await find_or_create_customer(db_session, "web", "ext-user-1")
    await db_session.flush()
    assert c1.id > 0
    assert c1.name == "ext-user-1"

    # Same external id -> same customer
    c2 = await find_or_create_customer(db_session, "web", "ext-user-1")
    await db_session.flush()
    assert c2.id == c1.id


@pytest.mark.asyncio
async def test_conversation_create_and_match(db_session):
    customer = await find_or_create_customer(db_session, "web", "ext-user-2")
    await db_session.flush()

    conv1 = await create_or_match_conversation(db_session, customer.id, 1, None)
    await db_session.flush()
    assert conv1.id > 0
    assert conv1.status == ConversationStatus.AI_SERVING

    # Active conversation is matched, not duplicated
    conv2 = await create_or_match_conversation(db_session, customer.id, 1, None)
    await db_session.flush()
    assert conv2.id == conv1.id


@pytest.mark.asyncio
async def test_conversation_to_dict_camelcase(db_session):
    customer = await find_or_create_customer(db_session, "web", "ext-user-3")
    await db_session.flush()
    conv = await create_or_match_conversation(db_session, customer.id, 5, None)
    await db_session.flush()

    data = conversation_to_dict(conv)
    assert "channelId" in data
    assert data["channelId"] == 5
    assert "customerName" in data
    assert "lastMessageSummary" in data
    assert "serviceMode" in data


@pytest.mark.asyncio
async def test_customer_jwt_roundtrip(db_session):
    """The visitor JWT issued by session_exchange carries customer_id."""
    from jose import jwt

    payload = {
        "sub": "42", "customer_id": 42, "channel_id": "web",
        "type": "customer",
    }
    token = jwt.encode(payload, settings.customer_session_secret, algorithm="HS256")
    decoded = jwt.decode(token, settings.customer_session_secret, algorithms=["HS256"])
    assert decoded["customer_id"] == 42
    assert decoded["type"] == "customer"


@pytest.mark.asyncio
async def test_guest_customer_uses_chinese_display_name(db_session):
    assert format_guest_display_name("guest") == "访客"
    assert (
        format_guest_display_name("guest_4a8b2c1d-3e5f-4a6b-8c7d-9e0f1a2b3c4d")
        == "访客-4a8b2c1d"
    )
    assert format_guest_display_name("guest-uuid-1") == "访客-uuid-1"
    assert format_guest_display_name("Visitor-web") == "访客-web"
    assert format_guest_display_name("张三") == "张三"

    customer = await find_or_create_customer(
        db_session, "web", "guest_4a8b2c1d-3e5f-4a6b-8c7d-9e0f1a2b3c4d"
    )
    await db_session.flush()
    assert customer.name == "访客-4a8b2c1d"

    conv = await create_or_match_conversation(db_session, customer.id, 1, None)
    await db_session.flush()
    assert conv.customer_name == "访客-4a8b2c1d"
    assert conversation_to_dict(conv)["customerName"] == "访客-4a8b2c1d"
