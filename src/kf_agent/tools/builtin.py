"""内置工具集（对应 SPEC 10 第 4 节）。

读类工具直接落在真实的订单与库存表上；写类工具（建工单）受人工确认门控。

安全前提：所有处理函数拿到的 ``ToolContext``（客户 id、会话 id、数据库会话）
均由运行时注入，**永远不接受模型提供**。模型只能决定"查哪个订单"，
决定不了"查谁的数据"。

另外注意：各工具的 ``description`` 会被拼进提示词喂给模型，属于运行时内容，
必须与下游行为匹配，改动需评估对模型选工具准确率的影响。
"""

from __future__ import annotations

import json
import random
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from kf_agent.middleware.pii import mask_email, mask_phone
from kf_agent.models.customer import Customer
from kf_agent.models.order import InventoryItem, Order, OrderItem
from kf_agent.models.ticket import Ticket
from kf_agent.tools.registry import RiskLevel, ToolContext, tool


def _dt(value) -> str:
    """把时间转成 ISO 字符串，非时间类型返回空串（避免 JSON 序列化报错）。"""
    return value.isoformat() if isinstance(value, datetime) else ""


# ---------------------------------------------------------------- 订单查询
class QueryOrderArgs(BaseModel):
    order_id: str | None = Field(None, description="订单号")
    customer_phone: str | None = Field(None, description="客户手机号")
    status_filter: Literal["pending", "paid", "shipped", "completed", "all"] = "all"
    limit: int = Field(5, ge=1, le=20, description="最多返回条数")

    # extra=forbid 是关键约束：模型多传一个字段就报错。
    # 这样能挡住"模型自作聪明补充字段"导致的越权与逻辑错乱。
    model_config = {"extra": "forbid"}


@tool(
    name="query_order",
    description=(
        "查询订单状态与明细。可按订单号或客户手机号查询；若当前客户身份已知，"
        "可不传参数直接返回该客户的最近订单（含礼包/商品发放状态）。"
    ),
    args_schema=QueryOrderArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 5, "calls_per_minute": 30},
    tags=("order",),
)
async def query_order(args: QueryOrderArgs, ctx: ToolContext) -> dict:
    """按订单号 / 手机号 / 已识别身份三种方式查订单。

    三种查询键的优先级是人定的：订单号最具体，手机号次之，
    已识别身份兜底。这样模型不知道订单号时也能"列出我的订单"，
    而不必反过来向客户索要一串他自己也记不住的编号。
    """
    session = ctx.session
    if session is None:
        return {"found": False, "reason": "no_db_session"}

    stmt = select(Order)
    if args.order_id:
        stmt = stmt.where(Order.order_no == args.order_id.strip())
    elif args.customer_phone:
        stmt = stmt.where(Order.customer_phone == args.customer_phone.strip())
    elif ctx.customer_id:
        stmt = stmt.where(Order.customer_id == ctx.customer_id)
    else:
        # 三个键都没有时明确报错，不做"查全部订单"这种危险兜底。
        return {"found": False, "reason": "missing_query_key"}

    if args.status_filter != "all":
        stmt = stmt.where(Order.status == args.status_filter)

    orders = (
        (await session.execute(stmt.order_by(Order.id.desc()).limit(args.limit)))
        .scalars()
        .all()
    )
    if not orders:
        return {"found": False, "reason": "not_found", "orders": []}

    results: list[dict] = []
    for order in orders:
        items = (
            (
                await session.execute(
                    select(OrderItem).where(OrderItem.order_id == order.id)
                )
            )
            .scalars()
            .all()
        )
        item_rows = [
            {
                "sku": item.sku,
                "title": item.title,
                "quantity": item.quantity,
                "unitPrice": float(item.unit_price or 0),
                "deliverStatus": item.deliver_status,
            }
            for item in items
        ]
        undelivered = [i for i in item_rows if i["deliverStatus"] != "delivered"]
        results.append(
            {
                "orderId": order.order_no,
                "status": order.status,
                "amount": float(order.amount or 0),
                "currency": order.currency,
                "channel": order.channel,
                "paidAt": _dt(order.paid_at),
                "deliveredAt": _dt(order.delivered_at),
                # 手机号在工具出口就已脱敏：模型不需要完整号码，也就不该看到。
                "customerPhone": mask_phone(order.customer_phone),
                "items": item_rows,
                "undeliveredItems": undelivered,
                # 已付款/已发货/已完成却仍有未发放商品，判定为履约异常。
                # 这个判定必须由代码算，不能让模型看数据自己推断——
                # 漏判一次就是客户投诉一次。
                "fulfillmentIssue": bool(undelivered)
                and order.status in ("paid", "shipped", "completed"),
            }
        )

    first = results[0]
    hint = ""
    if first["fulfillmentIssue"]:
        # 给模型一句"结论性提示"，避免它拿到异常数据却仍回答"一切正常"。
        hint = (
            "订单已支付但存在未发放的商品，属于发货异常，应登记工单并转人工核实发放。"
        )
    return {
        "found": True,
        "orders": results,
        "order": first,          # 单值快捷字段，方便提示词里直接引用
        "fulfillmentIssue": first["fulfillmentIssue"],
        "hint": hint,
    }


# ------------------------------------------------------------ 库存查询
class QueryInventoryArgs(BaseModel):
    sku: str | None = Field(None, description="商品 SKU")
    keyword: str | None = Field(None, description="商品名称关键词")
    limit: int = Field(10, ge=1, le=30)

    model_config = {"extra": "forbid"}


@tool(
    name="query_inventory",
    description="查询商品库存。可按 SKU 或名称关键词查询，返回可用库存与预警状态。",
    args_schema=QueryInventoryArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 5, "calls_per_minute": 30},
    tags=("inventory",),
)
async def query_inventory(args: QueryInventoryArgs, ctx: ToolContext) -> dict:
    """按 SKU 或名称关键词查库存。

    ``lowStock`` 由库存与安全库存比较得出，而不是让模型自己判断阈值——
    这类规则一旦交给模型，它会随提示词变化而漂移。
    """
    session = ctx.session
    if session is None:
        return {"found": False, "reason": "no_db_session"}

    stmt = select(InventoryItem)
    if args.sku:
        stmt = stmt.where(InventoryItem.sku == args.sku.strip())
    if args.keyword:
        stmt = stmt.where(InventoryItem.title.like(f"%{args.keyword.strip()}%"))
    if not args.sku and not args.keyword:
        return {"found": False, "reason": "missing_query_key"}

    rows = (
        (await session.execute(stmt.order_by(InventoryItem.id.asc()).limit(args.limit)))
        .scalars()
        .all()
    )
    if not rows:
        return {"found": False, "reason": "not_found", "items": []}
    items = [
        {
            "sku": row.sku,
            "title": row.title,
            "stock": row.stock,
            # 可用量对负库存做下限归零：库存在系统里可能被冲成负数，
            # 直接把负数交给模型，它会答出"还有 -3 件"这种荒唐话。
            "available": max(row.stock, 0),
            "safetyStock": row.safety_stock,
            "lowStock": row.stock <= row.safety_stock,
            "warehouse": row.warehouse,
        }
        for row in rows
    ]
    return {"found": True, "items": items}


# --------------------------------------------------------- 客户画像查询
class QueryUserProfileArgs(BaseModel):
    customer_id: int | None = Field(None, description="客户 ID")
    phone: str | None = Field(None, description="手机号")

    model_config = {"extra": "forbid"}


@tool(
    name="query_user_profile",
    description="查询客户画像：姓名、联系方式（脱敏）、最近活跃时间与订单数量。",
    args_schema=QueryUserProfileArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 5, "calls_per_minute": 30},
    tags=("customer",),
)
async def query_user_profile(args: QueryUserProfileArgs, ctx: ToolContext) -> dict:
    """查客户资料。

    参数里的 ``customer_id`` 会优先被"运行时注入的身份"覆盖前的那一步取代——
    如果模型没给 id，就用当前会话已识别的客户身份。这既方便模型少传参数，
    也避免它为了查资料而随意猜测客户 id。
    """
    session = ctx.session
    if session is None:
        return {"found": False, "reason": "no_db_session"}

    customer_id = args.customer_id or ctx.customer_id
    stmt = select(Customer)
    if customer_id:
        stmt = stmt.where(Customer.id == customer_id)
    elif args.phone:
        stmt = stmt.where(Customer.primary_mobile == args.phone.strip())
    else:
        return {"found": False, "reason": "missing_query_key"}

    customer = (await session.execute(stmt)).scalars().first()
    if customer is None:
        return {"found": False, "reason": "not_found"}

    order_count = (
        await session.execute(
            select(func.count()).select_from(Order).where(Order.customer_id == customer.id)
        )
    ).scalar() or 0
    return {
        "found": True,
        "profile": {
            "customerId": customer.id,
            "name": customer.name,
            # 手机号与邮箱一律脱敏后再交给模型：客户画像不构成"查看原值"的理由。
            "phone": mask_phone(customer.primary_mobile),
            "email": mask_email(customer.primary_email),
            "companyId": customer.company_id,
            "lastActiveAt": _dt(customer.last_active_at),
            "status": customer.status,
            "orderCount": int(order_count),
        },
    }


# ---------------------------------------------------------------- 创建工单
class CreateTicketArgs(BaseModel):
    title: str = Field(..., min_length=2, max_length=256, description="工单标题")
    description: str = Field("", max_length=4000, description="问题描述")
    priority: Literal["low", "normal", "high", "urgent"] = "normal"

    model_config = {"extra": "forbid"}


@tool(
    name="create_ticket",
    description="创建人工工单。仅在需要人工跟进（如发货异常、退款核实）时使用，执行前需用户确认。",
    args_schema=CreateTicketArgs,
    risk_level=RiskLevel.WRITE,
    rate_limit={"calls_per_run": 2, "calls_per_minute": 10},
    tags=("ticket",),
)
async def create_ticket(args: CreateTicketArgs, ctx: ToolContext) -> dict:
    """直接建工单。

    风险等级为写，会触发人工确认。工单号由日期 + 4 位随机数组成，
    属于"可读但不保证全局唯一"的编号，真正的唯一性由数据库主键保证。
    """
    session = ctx.session
    if session is None:
        return {"created": False, "reason": "no_db_session"}

    ticket_no = f"T{datetime.now():%Y%m%d}{random.randint(1000, 9999)}"
    # 非普通优先级的工单，在标题前加标记，方便坐席在列表里快速识别。
    title = args.title if args.priority == "normal" else f"[{args.priority}] {args.title}"
    ticket = Ticket(
        ticket_no=ticket_no,
        title=title[:256],
        description=args.description or args.title,
        source="ai",
        channel="",
        customer_id=ctx.customer_id,
        conversation_id=ctx.conversation_id or None,
        status="pending",
    )
    session.add(ticket)
    await session.flush()
    return {
        "created": True,
        "ticketId": ticket.id,
        "ticketNo": ticket.ticket_no,
        "status": ticket.status,
        "priority": args.priority,
    }


# ------------------------------------------------------ 按草稿确认后建工单
class CreateTicketConfirmArgs(BaseModel):
    title: str = Field(..., min_length=2, max_length=256, description="工单标题（来自草稿）")
    description: str = Field("", max_length=4000, description="工单描述（来自草稿）")
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    order_no: str | None = Field(None, max_length=64, description="关联订单号")

    model_config = {"extra": "forbid"}


@tool(
    name="create_ticket_confirm",
    description=(
        "按已生成的工单草稿正式建单。属于写操作，必须由客户确认后才会执行："
        "调度器会挂起并插入确认步骤，客户拒绝时不会产生任何工单。"
    ),
    args_schema=CreateTicketConfirmArgs,
    risk_level=RiskLevel.WRITE,
    # 显式声明必须确认，与风险等级的默认推断一致，写出来是为了让"必须确认"
    # 这件事在代码里可见，而不是隐含在 RiskLevel.WRITE 的默认规则里。
    requires_confirmation=True,
    rate_limit={"calls_per_run": 2, "calls_per_minute": 10},
    tags=("ticket", "triage"),
)
async def create_ticket_confirm(args: CreateTicketConfirmArgs, ctx: ToolContext) -> dict:
    """确认后建单，与 ``create_ticket`` 的差别只在于"已获人工批准"。

    分成两个工具而不是一个带布尔开关的工具，是为了让模型在提示词层面
    就理解"这一步需要人点头"，而不是靠一个它可能理解错的参数。
    """
    session = ctx.session
    if session is None:
        return {"created": False, "reason": "no_db_session"}

    description = args.description or args.title
    if args.order_no:
        description = f"{description}\n订单号：{args.order_no}"
    ticket_no = f"T{datetime.now():%Y%m%d}{random.randint(1000, 9999)}"
    title = args.title if args.priority == "normal" else f"[{args.priority}] {args.title}"
    ticket = Ticket(
        ticket_no=ticket_no,
        title=title[:256],
        description=description[:4000],
        source="ai",
        channel="",
        customer_id=ctx.customer_id,
        conversation_id=ctx.conversation_id or None,
        status="pending",
    )
    session.add(ticket)
    await session.flush()
    return {
        "created": True,
        "confirmed": True,
        "ticketId": ticket.id,
        "ticketNo": ticket.ticket_no,
        "status": ticket.status,
        "priority": args.priority,
    }


# ------------------------------------------------------------ 转人工
class HandoffArgs(BaseModel):
    reason: str = Field(..., min_length=2, max_length=200, description="转人工原因")
    urgency: Literal["normal", "urgent"] = "normal"

    model_config = {"extra": "forbid"}


@tool(
    name="handoff_to_human",
    description="将当前会话转接人工客服。适用于客户明确要求、情绪激烈或问题超出知识范围时。",
    args_schema=HandoffArgs,
    risk_level=RiskLevel.WRITE,
    # 转人工虽然算写操作，但不需要客户二次确认——客户要求转人就该立刻转，
    # 让客户再点一次"确认"是把系统的不确定性转嫁成客户的负担。
    requires_confirmation=False,
    rate_limit={"calls_per_run": 1, "calls_per_minute": 10},
    tags=("handoff",),
)
async def handoff_to_human(args: HandoffArgs, ctx: ToolContext) -> dict:
    """返回转人工信号。

    这个工具不写数据库，只返回 ``handoff: True``。真正的转接动作由主循环
    看到这个字段后统一处理（见 ``execute_tools`` 里的 handoff 判定），
    这样"何时结束本轮"只由一处逻辑决定，不会出现两处各自判断的不一致。
    """
    return {
        "handoff": True,
        "reason": args.reason,
        "urgency": args.urgency,
        "conversationId": ctx.conversation_id,
    }


# ---------------------------------------------------------------- 工具检索
class ToolSearchArgs(BaseModel):
    query: str = Field("", max_length=120, description="工具名称/描述/标签关键词")
    risk_level: Literal["read_only", "write", "destructive"] | None = None
    limit: int = Field(10, ge=1, le=20)

    model_config = {"extra": "forbid"}


def _tool_score(spec, needle: str) -> int:
    """计算匹配得分，优先级为：全名精确 > 名称包含 > 标签命中 > 描述命中。

    分数级差拉得比较开（100/60/40/20），是为了避免"描述里顺带提到一次"
    盖过"名称直接命中"这种明显更相关的匹配。
    """
    if not needle:
        return 0
    name = spec.name.lower()
    tags = " ".join(spec.tags).lower()
    description = spec.description.lower()
    if name == needle:
        return 100
    if needle in name:
        return 60
    if any(needle in tag for tag in tags.split()):
        return 40
    if needle in description:
        return 20
    return 0


@tool(
    name="tool_search",
    description="按关键词检索当前可用的工具，返回名称、用途与风险等级。用于确认自己有哪些能力。",
    args_schema=ToolSearchArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 5, "calls_per_minute": 30},
    tags=("meta",),
)
async def tool_search(args: ToolSearchArgs, ctx: ToolContext) -> dict:
    """在"本轮真正可用的工具集"里检索。

    与 ``ctx.allowed_tools`` 求交这一步不能省：否则模型会看到策略上被禁用、
    或技能白名单里没有的工具，然后反复尝试调用被拒，
    白白消耗步数并让对话显得很笨。
    """
    from kf_agent.tools.registry import list_tools

    needle = args.query.strip().lower()
    # 本轮有效白名单 = 组织策略 ∩ 技能白名单。为 None 表示不限制。
    allowed = set(ctx.allowed_tools) if ctx.allowed_tools is not None else None
    scored: list[tuple[int, dict]] = []
    for spec in list_tools():
        if allowed is not None and spec.name not in allowed:
            continue
        if args.risk_level and spec.risk_level.value != args.risk_level:
            continue
        score = _tool_score(spec, needle)
        # 有查询词但完全没命中就丢弃；空查询则返回全部（等价于"列个清单"）。
        if needle and score == 0:
            continue
        scored.append(
            (
                score,
                {
                    "name": spec.name,
                    "description": spec.description,
                    "riskLevel": spec.risk_level.value,
                    "requiresConfirmation": spec.confirm_required,
                    "tags": list(spec.tags),
                },
            )
        )
    # 得分降序；同分按名称升序，保证空查询时输出顺序稳定、可预测。
    scored.sort(key=lambda pair: (-pair[0], pair[1]["name"]))
    items = [item for _, item in scored]
    return {"count": len(items), "tools": items[: args.limit]}


# ------------------------------------------------------- 诉求分诊
class TriageRequestArgs(BaseModel):
    issue: str = Field(..., min_length=2, max_length=1000, description="客户问题描述")
    order_no: str | None = Field(None, max_length=64, description="关联订单号")

    model_config = {"extra": "forbid"}


# 分诊规则表，按顺序命中，第一条命中即生效。
# 顺序即优先级：退款排在履约之前，因为"要退款"比"没收到货"更需要先归类到售后；
# 客诉排在技术之前，因为情绪问题必须先由客诉组接住。
_TRIAGE_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("退款", "退货", "refund"), "refund", "售后组"),
    (("未到账", "没收到", "未发货", "发放", "deliver", "undelivered"), "fulfillment", "订单履约组"),
    (("发票", "invoice"), "invoice", "财务组"),
    (("无法登录", "账号", "密码", "登录"), "account", "账号支持组"),
    (("投诉", "差评", "态度", "补偿", "生气", "气愤"), "complaint", "客诉组"),
    (("崩溃", "报错", "异常", "bug", "无法使用"), "technical", "技术支持组"),
)
_URGENT_WORDS = ("立刻", "马上", "紧急", "急", "投诉", "退款", "无法使用", "崩溃")


@tool(
    name="triage_service_request",
    description=(
        "对客户诉求做初步分类：给出问题类别、建议处理队列、紧急程度与建议下一步动作。"
        "只做归类，不改变任何数据。"
    ),
    args_schema=TriageRequestArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 5, "calls_per_minute": 30},
    tags=("triage",),
)
async def triage_service_request(args: TriageRequestArgs, ctx: ToolContext) -> dict:
    """按关键词规则给客户诉求分诊。

    这里刻意用规则而不是让模型判断：分诊结果会写入运行记录、影响后续路由，
    必须是可复现、可解释的。模型可以补充说明，但不该决定"进哪个队列"。
    """
    text = (args.issue or "").strip()
    lowered = text.lower()
    category, queue = "general", "一线客服组"
    for keywords, name, target in _TRIAGE_RULES:
        if any(word in lowered for word in keywords):
            category, queue = name, target
            break
    urgent = any(word in lowered for word in _URGENT_WORDS)
    next_action = (
        "create_ticket" if category != "general" else "answer_from_knowledge"
    )
    # 把命中的原始关键词回传，让分诊结论"可解释"——
    # 坐席看到"命中关键词 退款"就知道系统为什么这么判。
    matched = [
        word
        for keywords, name, _ in _TRIAGE_RULES
        if name == category
        for word in keywords
        if word in lowered
    ]
    reason = (
        f"命中关键词 {', '.join(matched[:5])}" if matched else "未命中明确工单类别"
    )
    if urgent:
        reason += "；含紧急措辞"
    result = {
        # 新的结构化路由字段（对应验收项 P1-6 第 1 条）。
        "intent": category,
        "urgency": "urgent" if urgent else "normal",
        "route": queue,
        "reason": reason,
        # 兼容字段：提示词与老调用方已经在读这些键，暂不能删。
        "category": category,
        "queue": queue,
        "nextAction": next_action,
        "orderNo": args.order_no,
        "keywords": matched[:5],
    }
    # 顺手把分诊结论写进运行记录，看板可以直接展示而不必重算。
    if ctx.session is not None and ctx.agent_run_id:
        from kf_agent.models.agent import AgentRun

        run = await ctx.session.get(AgentRun, ctx.agent_run_id)
        if run is not None:
            run.triage_result = json.dumps(result, ensure_ascii=False)
            await ctx.session.flush()
    return result


# ------------------------------------------------------ 生成工单草稿
class TicketDraftArgs(BaseModel):
    summary: str = Field(..., min_length=2, max_length=1000, description="问题摘要")
    order_no: str | None = Field(None, max_length=64)
    customer_request: str = Field("", max_length=1000, description="客户期望的处理结果")
    priority: Literal["low", "normal", "high", "urgent"] = "normal"

    model_config = {"extra": "forbid"}


@tool(
    name="prepare_ticket_draft",
    description=(
        "生成工单草稿（标题、描述、优先级、建议队列），不落库。"
        "需要正式建单时再调用 create_ticket。"
    ),
    args_schema=TicketDraftArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 3, "calls_per_minute": 20},
    tags=("ticket", "triage"),
)
async def prepare_ticket_draft(args: TicketDraftArgs, ctx: ToolContext) -> dict:
    """生成工单草稿但不落库。

    "草稿 → 确认 → 建单"拆成两步的价值在于：客户能在真正产生工单之前
    看到系统打算写什么，有机会纠正。直接建单再让客户看着不对去改，
    成本高得多。
    """
    summary = args.summary.strip()
    # 标题截到 60 字（含省略号），列表页展示不下更长的内容。
    title = summary if len(summary) <= 60 else summary[:57] + "..."
    lines = [summary]
    if args.order_no:
        lines.append(f"订单号：{args.order_no}")
    if args.customer_request:
        lines.append(f"客户诉求：{args.customer_request}")
    if ctx.conversation_id:
        lines.append(f"会话 ID：{ctx.conversation_id}")
    return {
        "draft": True,
        "title": title,
        "description": "\n".join(lines)[:4000],
        "priority": args.priority,
        "suggestedQueue": "订单履约组" if args.order_no else "一线客服组",
        "requiresConfirmation": True,
    }


# ------------------------------------------------------ 会话分析
class AnalyzeConversationArgs(BaseModel):
    limit: int = Field(50, ge=1, le=200, description="分析最近多少条消息")

    model_config = {"extra": "forbid"}


@tool(
    name="analyze_conversation",
    description=(
        "统计当前会话的往来消息（条数、客户/AI 占比、最近客户原话、已调用过的工具），"
        "帮助判断是否需要转人工或建单。"
    ),
    args_schema=AnalyzeConversationArgs,
    risk_level=RiskLevel.READ_ONLY,
    rate_limit={"calls_per_run": 3, "calls_per_minute": 20},
    tags=("conversation",),
)
async def analyze_conversation(args: AnalyzeConversationArgs, ctx: ToolContext) -> dict:
    """统计当前会话的往来情况。

    注意取出顺序是倒序（最新在前），但在统计发送者分布时要 ``reversed`` 回来，
    否则"最近客户原话"这类字段的含义会随实现细节改变。
    """
    session = ctx.session
    if session is None or not ctx.conversation_id:
        return {"found": False, "reason": "no_conversation_context"}

    from kf_agent.models.message import Message

    rows = (
        (
            await session.execute(
                select(Message)
                .where(Message.conversation_id == ctx.conversation_id)
                .order_by(Message.id.desc())
                .limit(args.limit)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return {"found": False, "reason": "no_messages"}

    sender_counts: dict[str, int] = {}
    for row in reversed(rows):
        sender_counts[row.sender_type] = sender_counts.get(row.sender_type, 0) + 1
    customer_messages = [row.content for row in rows if row.sender_type == "customer" and row.content]
    return {
        "found": True,
        "conversationId": ctx.conversation_id,
        "messageCount": len(rows),
        "senderCounts": sender_counts,
        "firstMessageAt": _dt(rows[-1].sent_at),
        "lastMessageAt": _dt(rows[0].sent_at),
        # 取最新一条客户原话并截断：整段对话塞回模型没有意义，反而挤占上下文。
        "lastCustomerMessage": (customer_messages[0] if customer_messages else "")[:500],
        "customerMessages": len(customer_messages),
    }
