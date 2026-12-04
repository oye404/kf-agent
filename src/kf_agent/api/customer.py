"""客户接口：访客会话换取（``/api/customer/session_exchange``）。

前端组件（``web/lib/api/im.ts``）**不发送请求体**——渠道与访客身份都在请求头里：
``X-Channel-Id``、``X-External-Id``、``X-External-Name``，
或者一个 ``Authorization: Bearer <支持端用户令牌>``。
它期望的响应是 ``{customerSessionToken, expiresAt, identityKey, customer: {id, name}}``。

历史踩坑：旧实现要求 JSON 请求体里带 ``channel_id``，返回的字段名却是
``access_token`` / ``expires_at``。结果每一次会话换取都失败，聊天组件永远拿不到身份，
表现为"打开页面就发不出消息"。这类"字段名契约不一致"的故障最难查，
因为两边看上去都正常。
"""

from __future__ import annotations

import uuid as uuid_lib
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Request
from jose import jwt
from jose.exceptions import JWTError
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.infra.db import get_db
from kf_agent.repositories.conversation_repo import (
    find_or_create_customer,
    format_guest_display_name,
    get_channel_by_external_id,
)
from kf_agent.schemas.common import ErrorCode, JsonResult

router = APIRouter()

CUSTOMER_SESSION_TOKEN_HEADER = "X-Customer-Session-Token"
CUSTOMER_SESSION_EXPIRES_HEADER = "X-Customer-Session-Expires-At"


async def _body(request: Request) -> dict:
    """读取请求体。前端组件根本不发请求体，因此异常即视为空。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 前端组件完全不发送请求体
        return {}
    return body if isinstance(body, dict) else {}


def _resolve_user_token_identity(user_token: str) -> tuple[str, str]:
    """从支持端用户令牌里解析出稳定的访客身份（external_id, 展示名）。

    支持端签发的用户令牌是 HS256 JWT，payload 里带 ``userId`` / ``name``。
    这里不校验签名——验签密钥在支持端侧，客服平台拿不到，且历史实现也从未
    校验过；整段 JWT 动辄 190+ 字符，直接当 external_id 会撞上字段的 128
    字符上限导致 500。解析出短而稳定的 userId 才能既避开超长，又让同一用户
    每次换取会话都回到同一条客户记录。
    """
    try:
        claims = jwt.get_unverified_claims(user_token)
    except JWTError:
        return "", ""
    if not isinstance(claims, dict):
        return "", ""
    user_id = str(claims.get("userId") or "").strip()
    name = str(claims.get("name") or "").strip()
    return user_id[:128], name[:128]


@router.post("/session_exchange", response_model=JsonResult)
async def session_exchange(
    request: Request,
    x_channel_id: str | None = Header(None),
    x_external_id: str | None = Header(None),
    x_external_name: str | None = Header(None),
    authorization: str | None = Header(None),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """签发访客令牌，同时创建或找回客户记录。

    渠道标识的来源按优先级取三处：请求头 > 请求体 > 查询参数。
    这是为了兼容不同版本的组件与老链接——它们传渠道的方式各不相同，
    少支持一种就会有一批用户的会话换不出来。
    """
    body = await _body(request)
    channel_key = (
        (x_channel_id or "").strip()
        or str(body.get("channelId") or body.get("channel_id") or "").strip()
        or request.query_params.get("channelId", "").strip()
    )
    if not channel_key:
        return JsonResult(
            success=False, errorCode=ErrorCode.INVALID_PARAM, message="X-Channel-Id required"
        )

    external_id = (x_external_id or "").strip()
    external_name = unquote(x_external_name) if x_external_name else ""
    user_token = ""
    if authorization and authorization.lower().startswith("bearer "):
        user_token = authorization.split(" ", 1)[1].strip()
    if not external_id and user_token:
        # JWT 用户令牌不能原样当 external_id：太长（撞 128 上限）且每次签发
        # 都不同。解析出其中的 userId 作为稳定身份，解析失败再退回令牌本身。
        token_user_id, token_name = _resolve_user_token_identity(user_token)
        external_id = token_user_id or user_token[:128]
        if token_name and not external_name:
            external_name = token_name
    if not external_id:
        # 连身份都没有的游客也需要一个"本标签页内稳定"的键，
        # 否则他每刷新一次就会被当成一个新客户，历史对话全部丢失。
        external_id = f"guest-{uuid_lib.uuid4().hex}"

    channel = await get_channel_by_external_id(session, channel_key)
    channel_db_id = channel.id if channel else 0
    default_agent_id = channel.ai_agent_id if channel else None

    customer = await find_or_create_customer(
        session,
        channel_id=channel_key,
        external_id=external_id,
        name=external_name,
        channel_db_id=channel_db_id,
    )
    await session.flush()

    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=settings.customer_session_ttl_minutes)
    # 令牌里带齐后续要用的上下文：客户 id、渠道（字符串键与数据库 id 各一份）、
    # 默认智能体。这样后面的接口不必为了这些信息反复查库。
    # ``type: "customer"`` 是信任域的标记，缺了它就无法与员工令牌区分。
    token = jwt.encode(
        {
            "sub": str(customer.id),
            "customer_id": customer.id,
            "channel_id": channel_key,
            "channel_db_id": channel_db_id,
            "ai_agent_id": default_agent_id,
            "external_id": external_id,
            "exp": expires_at,
            "type": "customer",
        },
        settings.customer_session_secret,
        algorithm="HS256",
    )

    response = JsonResult(
        data={
            "customerSessionToken": token,
            "expiresAt": expires_at.isoformat(),
            "identityKey": f"guest:{external_id}",
            "customer": {"id": customer.id, "name": format_guest_display_name(customer.name)},
        }
    )
    return response


@router.get("/session", response_model=JsonResult)
async def current_session(
    authorization: str | None = Header(None),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """把访客会话原样回显，供刷新后的组件重新校验登录态。

    注意这里会重新查一次客户记录：客户端持有的令牌可能对应一个已被合并
    （``merged_into_id`` 指向别处）或已删除的客户，直接信任令牌里的 id
    会拿到一个不存在的主体。
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        return JsonResult(
            success=False, errorCode=ErrorCode.UNAUTHORIZED, message="Not authenticated"
        )
    from kf_agent.api.conversation import customer_from_token

    claims = customer_from_token(authorization)
    if not claims:
        return JsonResult(
            success=False, errorCode=ErrorCode.UNAUTHORIZED, message="Not authenticated"
        )
    customer_id = int(claims.get("customer_id") or 0)
    from kf_agent.models.customer import Customer

    customer = await session.get(Customer, customer_id)
    if customer is None:
        return JsonResult(
            success=False, errorCode=ErrorCode.NOT_FOUND, message="Customer not found"
        )
    return JsonResult(
        data={
            "customerId": customer.id,
            "name": format_guest_display_name(customer.name),
            "externalId": customer.external_id,
            "channelId": claims.get("channel_db_id") or 0,
        }
    )
