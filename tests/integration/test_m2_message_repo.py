"""M2 integration tests: message repository idempotency."""

from __future__ import annotations

import pytest

from kf_agent.repositories import create_message, list_messages, mark_read


@pytest.mark.asyncio
async def test_create_message_with_idempotency(db_session):
    msg1, created1 = await create_message(
        db_session,
        conversation_id=1,
        client_msg_id="cli-001",
        content="我充值的68块礼包没到账",
    )
    assert created1 is True
    assert msg1.sender_type == "customer"

    # Duplicate send with same (conversation_id, client_msg_id)
    msg2, created2 = await create_message(
        db_session,
        conversation_id=1,
        client_msg_id="cli-001",
        content="重复消息",
    )
    assert created2 is False
    assert msg2.id == msg1.id
    assert msg2.content == "我充值的68块礼包没到账"  # original preserved


@pytest.mark.asyncio
async def test_different_conversation_same_client_id(db_session):
    msg1, c1 = await create_message(db_session, conversation_id=1, client_msg_id="x", content="a")
    msg2, c2 = await create_message(db_session, conversation_id=2, client_msg_id="x", content="b")
    assert c1 and c2
    assert msg1.id != msg2.id


@pytest.mark.asyncio
async def test_list_and_mark_read(db_session):
    for i in range(3):
        await create_message(db_session, conversation_id=5, client_msg_id=f"m-{i}", content=f"msg{i}")
    await db_session.flush()

    msgs = await list_messages(db_session, conversation_id=5)
    assert len(msgs) == 3
    assert [m.content for m in msgs] == ["msg0", "msg1", "msg2"]

    # cursor pagination
    msgs2 = await list_messages(db_session, conversation_id=5, cursor=msgs[0].id)
    assert len(msgs2) == 2

    # mark read
    count = await mark_read(db_session, conversation_id=5, message_id=msgs[1].id)
    assert count == 2
    reread = await mark_read(db_session, conversation_id=5, message_id=msgs[1].id)
    assert reread == 0
