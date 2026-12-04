"""访客对话演示的幂等种子数据。

演示故事只有一个投诉——"我花 ¥68 买了礼包却一直没到账"——要让这件事成立的五样
东西缺一不可，而单靠挂件做不到：知识库里的标准答案、绑定该知识库的智能体、
访客落地的网页渠道、访客身份、以及那笔"已支付未发放"、会被 ``query_order``
读到的订单。

所有查询都按自然键进行，所有字段都就地对齐，因此种子可以对已有的开发数据库
反复重跑而不会产生重复行。

订单绑定在 ``demo-visitor`` 这个身份上，所以打开
``/support/chat?externalId=demo-visitor`` 后，``query_order()`` 仅凭会话就能
解析出订单（访客无需手输订单号）。
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.infra.db import get_session_factory
from kf_agent.knowledge.service import ingest_document
from kf_agent.models.agent import AIAgent
from kf_agent.models.channel import Channel
from kf_agent.models.customer import Customer
from kf_agent.models.knowledge import KnowledgeBase, KnowledgeDocument
from kf_agent.models.order import InventoryItem, Order, OrderItem

DEMO_KB_NAME = "售后知识库"
DEMO_DOC_TITLE = "礼包到账时效"
DEMO_DOC_CONTENT = (
    "充值礼包一般在支付成功后 5 分钟内自动到账。\n"
    "若超过 30 分钟仍未到账，先核对订单状态：订单已支付、但礼包发放状态仍为 pending 的，"
    "属于发放异常，客服应登记工单并转人工核实发放。\n"
    "礼包到账后可在「我的礼包」中查看；手机号充值的礼包以运营商短信为准。"
)

DEMO_AGENT_NAME = "客服助手"
DEMO_CHANNEL_CODE = "web-demo"
DEMO_CHANNEL_CONFIG: dict[str, Any] = {
    "welcome": "您好，有什么可以帮您？",
    "title": "在线客服",
    "subtitle": "有问题随时问我",
    "themeColor": "#2563eb",
    "theme": {"color": "#2563eb"},
    "position": "right-bottom",
}

DEMO_VISITOR_EXTERNAL_ID = "demo-visitor"
DEMO_VISITOR_NAME = "演示客户"
DEMO_VISITOR_PHONE = "13800000001"
DEMO_ORDER_NO = "KF202611170001"
DEMO_SKU = "GIFT-68"
DEMO_SKU_TITLE = "68元充值礼包"
DEMO_ORDER_AMOUNT = 68.00


async def _first(session: AsyncSession, stmt) -> Any:
    return (await session.execute(stmt)).scalars().first()


async def seed_demo(session: AsyncSession, *, index: bool = True) -> dict[str, Any]:
    """确保演示所需的知识库/智能体/渠道/访客/订单都存在。

    返回按资源分组的报告，每项至少含 ``id`` 与 ``created``。
    ``index=False`` 会跳过知识库的分块重建（用于离线运行与单元测试，
    因为建索引依赖向量模型）。
    """
    report: dict[str, Any] = {}

    # ---------------------------------------------------------- 知识库
    # 先按名称+组织查已有记录；存在即复用，避免重复插入。
    kb = await _first(
        session,
        select(KnowledgeBase).where(
            KnowledgeBase.name == DEMO_KB_NAME,
        ),
    )
    kb_created = kb is None
    if kb is None:
        kb = KnowledgeBase(
            name=DEMO_KB_NAME,
            description="演示：礼包到账与售后处理口径",
            knowledge_type="document",
            default_top_k=8,
            default_score_threshold=0.3,
            answer_mode=2,
            status=0,
        )
        session.add(kb)
        await session.flush()
    report["knowledgeBase"] = {"id": kb.id, "name": kb.name, "created": kb_created}

    # -------------------------------------------------------------- 文档
    doc = await _first(
        session,
        select(KnowledgeDocument).where(
            KnowledgeDocument.knowledge_base_id == kb.id,
            KnowledgeDocument.title == DEMO_DOC_TITLE,
        ),
    )
    doc_created = doc is None
    doc_updated = False
    if doc is None:
        doc = KnowledgeDocument(
            knowledge_base_id=kb.id,
            title=DEMO_DOC_TITLE,
            content_type="markdown",
            content=DEMO_DOC_CONTENT,
            status=0,
            index_status="pending",
            content_hash="",
        )
        session.add(doc)
        await session.flush()
    elif (doc.content or "") != DEMO_DOC_CONTENT:
        # 演示内容以种子为准：一旦发现不一致就覆盖，并把 updated 标记出来。
        doc.content = DEMO_DOC_CONTENT
        doc_updated = True
        await session.flush()

    index_result: dict[str, Any] | None = None
    # 只有新建、内容变更、或尚未建索引时才重建，避免每次重跑都白花向量化成本。
    if index and (doc_created or doc_updated or doc.index_status != "indexed"):
        index_result = await ingest_document(session, doc, knowledge_base=kb)
    report["document"] = {
        "id": doc.id,
        "title": doc.title,
        "created": doc_created,
        "updated": doc_updated,
        "indexStatus": doc.index_status,
        "index": index_result,
    }

    # ------------------------------------------------------------------ 智能体
    agent = await _first(
        session,
        select(AIAgent).where(
            AIAgent.name == DEMO_AGENT_NAME,
        ),
    )
    agent_created = agent is None
    if agent is None:
        agent = AIAgent(
            name=DEMO_AGENT_NAME,
            description="演示：查订单、按知识库回答、必要时转人工",
            status=0,
            max_steps=6,
            service_mode=3,
            knowledge_ids=str(kb.id),
            welcome_message=DEMO_CHANNEL_CONFIG["welcome"],
            handoff_mode="manual",
            fallback_mode="handoff",
        )
        session.add(agent)
        await session.flush()
    # 这个种子修复的原始 bug：智能体指向了一个并不存在的知识库 id，
    # 导致每一轮都在没有证据的情况下作答。这里强制把绑定改回真实的知识库 id。
    agent.knowledge_ids = str(kb.id)
    if not agent.welcome_message:
        agent.welcome_message = DEMO_CHANNEL_CONFIG["welcome"]
    await session.flush()
    report["agent"] = {
        "id": agent.id,
        "name": agent.name,
        "created": agent_created,
        "knowledgeIds": agent.knowledge_ids,
    }

    # ---------------------------------------------------------------- 渠道
    channel = await _first(
        session,
        select(Channel).where(Channel.channel_id == DEMO_CHANNEL_CODE),
    )
    channel_created = channel is None
    if channel is None:
        channel = Channel(
            name="网页客服渠道",
            channel_type="web",
            channel_id=DEMO_CHANNEL_CODE,
            ai_agent_id=agent.id,
            ai_agent_rollout_percent=100,
            config_json=json.dumps(DEMO_CHANNEL_CONFIG, ensure_ascii=False),
            remark="demo seed",
            status=0,
        )
        session.add(channel)
        await session.flush()
    else:
        # 已有渠道：补齐演示所需的绑定，但不覆盖运营已自定义的其它设置。
        if not channel.ai_agent_id:
            channel.ai_agent_id = agent.id
        if (channel.ai_agent_rollout_percent or 0) < 100:
            channel.ai_agent_rollout_percent = 100
        # 补上挂件需要的配置键，同时不覆盖渠道已自定义的值（老渠道只有 ``welcome``）。
        try:
            current = json.loads(channel.config_json or "{}")
        except json.JSONDecodeError:
            current = {}
        if not isinstance(current, dict):
            current = {}
        merged = dict(current)
        changed = False
        # 只在键缺失或为空时才写入种子值，保留既有运营配置。
        for key, value in DEMO_CHANNEL_CONFIG.items():
            if key not in merged or merged[key] in ("", None):
                merged[key] = value
                changed = True
        if changed:
            channel.config_json = json.dumps(merged, ensure_ascii=False)
        await session.flush()
    report["channel"] = {
        "id": channel.id,
        "code": channel.channel_id,
        "created": channel_created,
        "aiAgentId": channel.ai_agent_id,
    }

    # --------------------------------------------------------------- 访客
    # 访客按 external_id + 渠道定位：同一外部 id 在不同渠道是不同的人。
    customer = await _first(
        session,
        select(Customer).where(
            Customer.external_id == DEMO_VISITOR_EXTERNAL_ID,
            Customer.channel_id == channel.id,
        ),
    )
    customer_created = customer is None
    if customer is None:
        customer = Customer(
            user_id=0,
            external_id=DEMO_VISITOR_EXTERNAL_ID,
            channel_id=channel.id,
            name=DEMO_VISITOR_NAME,
            primary_mobile=DEMO_VISITOR_PHONE,
            status=0,
        )
        session.add(customer)
        await session.flush()
    elif not customer.primary_mobile:
        # 已存在但缺手机号时补上，保证订单能按手机号关联。
        customer.primary_mobile = DEMO_VISITOR_PHONE
        await session.flush()
    report["customer"] = {
        "id": customer.id,
        "externalId": customer.external_id,
        "phone": customer.primary_mobile,
        "created": customer_created,
    }

    # ------------------------------------------------------------------ 订单
    order = await _first(session, select(Order).where(Order.order_no == DEMO_ORDER_NO))
    order_created = order is None
    if order is None:
        order = Order(
            order_no=DEMO_ORDER_NO,
            customer_id=customer.id,
            customer_phone=DEMO_VISITOR_PHONE,
            status="paid",
            amount=DEMO_ORDER_AMOUNT,
            currency="CNY",
            channel="web",
            paid_at=datetime.now(UTC) - timedelta(hours=2),
            remark="演示：68 元充值礼包已支付未发放",
        )
        session.add(order)
        await session.flush()
    else:
        # 早期迁移把这个订单挂在了并不存在的 customer_id=1 上；
        # 这里重新绑定到演示访客，使订单能被该访客查到。
        if order.customer_id != customer.id:
            order.customer_id = customer.id
        if not order.customer_phone:
            order.customer_phone = DEMO_VISITOR_PHONE
        await session.flush()
    report["order"] = {
        "id": order.id,
        "orderNo": order.order_no,
        "status": order.status,
        "amount": float(order.amount or 0),
        "customerId": order.customer_id,
        "created": order_created,
    }

    # ------------------------------------------------------------- 订单明细
    item = await _first(
        session,
        select(OrderItem).where(
            OrderItem.order_id == order.id,
            OrderItem.sku == DEMO_SKU,
        ),
    )
    item_created = item is None
    if item is None:
        # deliver_status=pending 正是"已支付未发放"这个投诉故事的核心。
        item = OrderItem(
            order_id=order.id,
            sku=DEMO_SKU,
            title=DEMO_SKU_TITLE,
            quantity=1,
            unit_price=DEMO_ORDER_AMOUNT,
            deliver_status="pending",
        )
        session.add(item)
        await session.flush()
    report["item"] = {
        "id": item.id,
        "sku": item.sku,
        "deliverStatus": item.deliver_status,
        "created": item_created,
    }

    # -------------------------------------------------------------- 库存
    inventory = await _first(session, select(InventoryItem).where(InventoryItem.sku == DEMO_SKU))
    inventory_created = inventory is None
    if inventory is None:
        inventory = InventoryItem(
            sku=DEMO_SKU,
            title=DEMO_SKU_TITLE,
            stock=120,
            safety_stock=20,
            warehouse="WH-SH-01",
            status=0,
        )
        session.add(inventory)
        await session.flush()
    report["inventory"] = {"id": inventory.id, "created": inventory_created}

    return report


def demo_url(base_url: str = "http://localhost:3000") -> str:
    return (
        f"{base_url.rstrip('/')}/support/chat"
        f"?channelId={DEMO_CHANNEL_CODE}&externalId={DEMO_VISITOR_EXTERNAL_ID}"
    )


def _print_report(report: dict[str, Any], base_url: str) -> None:
    def mark(created: bool) -> str:
        return "新建" if created else "复用"

    kb = report["knowledgeBase"]
    doc = report["document"]
    agent = report["agent"]
    channel = report["channel"]
    customer = report["customer"]
    order = report["order"]
    item = report["item"]

    print("=== kf-agent demo seed ===")
    print(f"知识库  {kb['name']} (id={kb['id']})              [{mark(kb['created'])}]")
    index = doc.get("index") or {}
    # 有索引结果就展示分块/向量数，否则只展示索引状态。
    index_note = (
        f"索引 {index.get('chunks', 0)} chunks / {index.get('vectors', 0)} vectors "
        f"({index.get('mode')})"
        if index
        else f"索引 {doc['indexStatus']}"
    )
    print(f"文档    {doc['title']} (id={doc['id']})           [{mark(doc['created'])}] {index_note}")
    print(
        f"Agent   {agent['name']} (id={agent['id']})            "
        f"[{mark(agent['created'])}] knowledge_ids={agent['knowledgeIds']}"
    )
    print(
        f"渠道    {channel['code']} (id={channel['id']})              "
        f"[{mark(channel['created'])}] aiAgentId={channel['aiAgentId']}"
    )
    print(
        f"访客    {customer['externalId']} (id={customer['id']})     "
        f"[{mark(customer['created'])}] phone={customer['phone']}"
    )
    print(
        f"订单    {order['orderNo']}  {order['status']} ¥{order['amount']:.2f}  "
        f"customerId={order['customerId']}  [{mark(order['created'])}]"
    )
    print(f"明细    {item['sku']} deliver={item['deliverStatus']}  [{mark(item['created'])}]")
    print()
    print(f"访客演示：{demo_url(base_url)}")
    print("工作台：  http://localhost:3000/workbench")


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the kf-agent demo tenant (idempotent).")
    parser.add_argument(
        "--no-index",
        action="store_true",
        help="跳过知识库重建索引（离线或没有 embedding key 时使用）",
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:3000",
        help="仅用于打印访客演示地址，默认 http://localhost:3000",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args(argv)

    # 这里 CLI 的输出本身就是"产品"；SQL 回显（KF_AGENT_DEBUG）会把它淹没，故关掉。
    from kf_agent.config import settings

    settings.debug = False

    factory = get_session_factory()
    async with factory() as session:
        report = await seed_demo(session, index=not args.no_index)
        await session.commit()

    report["demoUrl"] = demo_url(args.base_url)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0
    _print_report(report, args.base_url)
    return 0
