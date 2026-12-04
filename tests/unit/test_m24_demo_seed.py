"""Demo seed: idempotency, agent→KB binding, and the widget config contract."""

from __future__ import annotations

import json

from sqlalchemy import func, select

from kf_agent.demo import seed_demo
from kf_agent.models.agent import AIAgent
from kf_agent.models.channel import Channel
from kf_agent.models.customer import Customer
from kf_agent.models.knowledge import KnowledgeBase, KnowledgeDocument
from kf_agent.models.order import InventoryItem, Order, OrderItem


async def _count(session, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar()


async def test_seed_is_idempotent_and_repairs_the_agent_knowledge_binding(db_session):
    first = await seed_demo(db_session, index=False)
    second = await seed_demo(db_session, index=False)

    # Same rows both times: a second run duplicates nothing.
    for key in ("knowledgeBase", "document", "agent", "channel", "customer", "order", "item"):
        assert first[key]["id"] == second[key]["id"], key
        assert second[key]["created"] is False, key
    for model in (
        KnowledgeBase,
        KnowledgeDocument,
        AIAgent,
        Channel,
        Customer,
        Order,
        OrderItem,
        InventoryItem,
    ):
        assert await _count(db_session, model) == 1, model.__name__

    # The bug the seed exists to repair: the agent pointed at a KB that did not exist.
    agent = await db_session.get(AIAgent, second["agent"]["id"])
    assert agent.knowledge_ids == str(second["knowledgeBase"]["id"])

    # The demo order belongs to the demo visitor, so query_order() resolves it
    # from the visitor session alone (no order number typed by the customer).
    order = await db_session.get(Order, second["order"]["id"])
    customer = await db_session.get(Customer, second["customer"]["id"])
    assert order.order_no == "KF202611170001"
    assert order.status == "paid"
    assert order.customer_id == customer.id
    assert customer.external_id == "demo-visitor"
    assert customer.primary_mobile == order.customer_phone == "13800000001"

    item = await db_session.get(OrderItem, second["item"]["id"])
    assert item.sku == "GIFT-68"
    assert item.deliver_status == "pending"


async def test_channel_config_exposes_the_widget_fields(create_crud_client):
    """``agent-desk-sdk.ts`` merges title/subtitle/themeColor from ``data``."""
    async with create_crud_client.test_factory() as session:
        session.add(
            Channel(
                name="网页客服渠道",
                channel_type="web",
                channel_id="web-demo",
                ai_agent_id=None,
                ai_agent_rollout_percent=100,
                config_json=json.dumps(
                    {
                        "welcome": "您好，有什么可以帮您？",
                        "title": "在线客服",
                        "subtitle": "有问题随时问我",
                        "themeColor": "#2563eb",
                    },
                    ensure_ascii=False,
                ),
                status=0,
            )
        )
        await session.commit()

    resp = await create_crud_client.get("/api/channel/config?channelId=web-demo")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["title"] == "在线客服"
    assert data["subtitle"] == "有问题随时问我"
    assert data["themeColor"] == "#2563eb"
    assert data["welcome"] == "您好，有什么可以帮您？"
