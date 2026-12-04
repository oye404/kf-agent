"""会话接口：创建或匹配、查询详情、关闭（补齐 P1 缺口，接的是真实数据库）。

访客身份来自客户侧 JWT，与员工令牌使用不同的密钥与不同的 ``type`` 声明，
两条信任域严格隔离。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.api.visitor import (
    conversation_for_customer,
    customer_claims_from_authorization,
    require_customer,
)
from kf_agent.infra.db import get_db
from kf_agent.repositories.conversation_repo import (
    close_conversation,
    conversation_view,
    create_or_match_conversation,
)
from kf_agent.schemas.common import ErrorCode, JsonResult

router = APIRouter()


def customer_from_token(authorization: str | None = Header(None)) -> dict:
    """从访客 JWT 里取客户身份声明（向后兼容别名）。

    真正的实现已收口到 :mod:`kf_agent.api.visitor`；这个包装保留是因为
    ``api/customer.py`` 等处仍在按旧路径导入。返回空字典表示"未登录"。
    """
    return customer_claims_from_authorization(authorization)


@router.post("/create_or_match", response_model=JsonResult)
async def create_or_match(
    claims: dict = Depends(customer_from_token),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """为该访客创建或匹配一条进行中的会话。

    组织、渠道、智能体全部取自令牌声明，而不是请求参数——
    否则访客改一个参数就能把会话挂到别人的渠道或智能体下。
    """
    customer_id = claims.get("customer_id", 0)
    if not customer_id:
        return JsonResult(
            success=False, errorCode=ErrorCode.UNAUTHORIZED, message="Customer session required"
        )
    conv = await create_or_match_conversation(
        session,
        customer_id=customer_id,
        channel_id=claims.get("channel_db_id"),
        ai_agent_id=claims.get("ai_agent_id"),
    )
    return JsonResult(data=await conversation_view(session, conv))


@router.get("/{conversation_id}", response_model=JsonResult)
async def get_conversation_api(
    conversation_id: int,
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """查询会话详情（要求会话归属：不是你的会话与不存在同样返回 NOT_FOUND）。"""
    conv = await conversation_for_customer(session, conversation_id, claims)
    if not conv:
        return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Conversation not found")
    return JsonResult(data=await conversation_view(session, conv))


@router.post("/close", response_model=JsonResult)
async def close_conversation_api(
    conversation_id: int,
    reason: str = "",
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """关闭会话（只有会话归属的访客可以关闭自己的会话）。

    返回固定的 ``status: 4``（已关闭）而不是回查数据库：
    关闭成功就是 4，回查只会多一次往返。
    """
    conv = await conversation_for_customer(session, conversation_id, claims)
    if conv is None:
        return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Conversation not found")
    ok = await close_conversation(session, conversation_id, reason)
    if not ok:
        return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Conversation not found")
    return JsonResult(data={"id": conversation_id, "status": 4})
