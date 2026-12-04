"""客户身份合并（需求 P1-9）。

同一个自然人在网页控件、企业微信、Telegram 各聊一次，历史上会生成三条
``Customer`` 记录：订单、会话、工单分别挂在不同的 id 下，于是坐席每换一个渠道
就面对一个"陌生人"。

合并的做法是保留一条主记录，把业务数据整体迁过去，旧记录只留一个别名
（``merged_into_id``）指向主记录，这样任何"之前存下的旧 id"仍能解析到正确的人。
合并是幂等的，且从不删除记录，审计与回滚因此都很简单。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.conversation import Conversation
from kf_agent.models.customer import Customer, CustomerContact
from kf_agent.models.order import Order
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket

#: 需要改挂到主客户名下的表及其列。
_MOVED_MODELS: tuple[tuple[Any, str], ...] = (
    (Conversation, "customer_id"),
    (Order, "customer_id"),
    (Ticket, "customer_id"),
    (CustomerContact, "customer_id"),
)


async def resolve_customer(session: AsyncSession, customer_id: int) -> int:
    """沿 ``merged_into_id`` 链一路追到主记录 id。

    用 ``seen`` 集合防环：理论上合并链不该成环，但历史脏数据可能构成 A->B->A，
    没有这道保护就会死循环。走到环里时返回当前节点，而不是报错。
    """
    current = int(customer_id or 0)
    seen: set[int] = set()
    while current and current not in seen:
        seen.add(current)
        row = await session.get(Customer, current)
        if row is None or not row.merged_into_id:
            return current
        current = int(row.merged_into_id)
    return current


async def _log_merge(
    session: AsyncSession,
    *,
    source_id: int,
    target_id: int,
    moved: dict[str, int],
    actor_id: int = 0,
) -> None:
    """写一条合并审计记录（落在通用资源表里）。

    复用 ``DashboardResource`` 而非单独建表，是为了让运营后台无需新增接口
    就能直接看到合并历史。
    """
    session.add(
        DashboardResource(
            resource="customer-merge",
            name=f"{source_id}->{target_id}",
            status=0,
            payload=json.dumps(
                {
                    "sourceId": source_id,
                    "targetId": target_id,
                    "actorId": actor_id,
                    "moved": moved,
                },
                ensure_ascii=False,
            ),
        )
    )
    await session.flush()


async def merge_customers(
    session: AsyncSession,
    *,
    source_id: int,
    target_id: int,
    actor_id: int = 0,
) -> dict[str, Any]:
    """把 ``source`` 的业务数据迁到 ``target``，并把 source 记为别名。

    返回 ``{"merged": bool, "sourceId", "targetId", "moved": {...}}``。
    重复调用是空操作（``merged: False``）——数据早就在正确的位置上。

    注意 target 自身可能也是别名，这里会先解析到它的主记录再动手，
    避免把数据挂到一条"中间态"记录上。
    """
    source = await session.get(Customer, int(source_id or 0))
    target = await session.get(Customer, int(target_id or 0))
    if source is None or target is None:
        raise LookupError("customer not found")
    target_id = await resolve_customer(session, target_id)
    if target_id != target.id:
        target = await session.get(Customer, target_id)
        if target is None:
            raise LookupError("customer not found")
    # 已被合并过的 source 不能再动：它下面的数据早已迁走，再迁会对不上账。
    if source.merged_into_id:
        return {
            "merged": False,
            "sourceId": source.id,
            "targetId": int(source.merged_into_id),
            "moved": {},
            "reason": "already_merged",
        }
    if source.id == target.id:
        return {"merged": False, "sourceId": source.id, "targetId": target.id, "moved": {}}

    moved: dict[str, int] = {}
    for model, column in _MOVED_MODELS:
        result = await session.execute(
            update(model).where(getattr(model, column) == source.id).values({column: target.id})
        )
        moved[model.__tablename__] = int(result.rowcount or 0)

    # 合并时补全主记录缺失的联系方式：source 有的、target 没有的才搬，不覆盖已有值。
    for field in ("primary_mobile", "primary_email"):
        if not getattr(target, field) and getattr(source, field):
            setattr(target, field, getattr(source, field))
    # 主记录若只是自动生成的占位名（guest_/guest-/Visitor-/访客- 前缀），用 source 的真实姓名替换。
    if (
        not target.name
        or target.name == "访客"
        or target.name.startswith(("guest_", "guest-", "Visitor-", "访客-", "访客_"))
    ):
        target.name = source.name or target.name

    source.merged_into_id = target.id
    source.status = 1
    await _log_merge(
        session,
        source_id=source.id,
        target_id=target.id,
        moved=moved,
        actor_id=actor_id,
    )
    await session.flush()
    return {
        "merged": True,
        "sourceId": source.id,
        "targetId": target.id,
        "moved": moved,
    }


async def bind_identity(
    session: AsyncSession,
    *,
    customer_id: int,
    mobile: str = "",
    email: str = "",
    actor_id: int = 0,
) -> dict[str, Any]:
    """为一个客户绑定强身份标识；若该标识已被占用则触发合并。

    手机号是跨渠道唯一的强标识：同号即同一人，因此"已在库里持有该号的记录"
    胜出，当前记录降级为它的别名。这是身份归一的唯一判据，不引入模糊匹配——
    误合并造成的串号远比合并遗漏更严重。
    """
    customer = await session.get(Customer, int(customer_id or 0))
    if customer is None:
        raise LookupError("customer not found")
    if customer.merged_into_id:
        return {
            "bound": False,
            "customerId": customer.id,
            "resolvedCustomerId": int(customer.merged_into_id),
            "reason": "already_merged",
        }

    mobile = (mobile or "").strip()
    email = (email or "").strip()
    if not mobile and not email:
        raise ValueError("mobile or email required")

    # 只与"有效主记录"比对：已合并的别名不参与，避免把数据串到废弃记录上。
    stmt = select(Customer).where(Customer.merged_into_id.is_(None), Customer.id != customer.id)
    if mobile:
        stmt = stmt.where(Customer.primary_mobile == mobile)
    else:
        stmt = stmt.where(Customer.primary_email == email)
    existing = (await session.execute(stmt.limit(1))).scalars().first()
    if existing is not None:
        result = await merge_customers(
            session, source_id=customer.id, target_id=existing.id, actor_id=actor_id
        )
        return {"bound": True, "customerId": customer.id, **result}

    if mobile:
        customer.primary_mobile = mobile
    if email:
        customer.primary_email = email
    await session.flush()
    return {"bound": True, "customerId": customer.id, "merged": False}


__all__ = ["bind_identity", "merge_customers", "resolve_customer"]
