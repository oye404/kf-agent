"""面向客户的支持门户接口（``/api/support/*``）。

支撑帮助中心组件：公开配置、访客令牌、注册登录。

持久化策略是**大部分复用通用资源表**（``t_dashboard_resource``，按 ``resource``
字段区分类型），只有用户与客户是真实表。用户和客户涉及身份与权限，必须是
强结构化的真实表。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.auth import hash_password
from kf_agent.config import settings
from kf_agent.infra.db import get_db
from kf_agent.models.customer import Customer
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.user import User
from kf_agent.schemas.common import ErrorCode, JsonResult

router = APIRouter()


def _ok(data: Any) -> JsonResult:
    return JsonResult(data=data)


def _err(code: int, message: str) -> JsonResult:
    return JsonResult(success=False, errorCode=code, message=message)


async def _body(request: Request) -> dict:
    """读取 JSON 请求体，非法体视为空字典（下面各端点自行做必填校验）。"""
    try:
        data = await request.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _payload(row: DashboardResource) -> dict:
    """把资源行里的 JSON 载荷取出为字典。

    ``setdefault`` 而不是直接赋值是有意的：载荷里如果已经带了 id / status，
    以载荷为准（那是业务写入时的值），只有缺字段时才用行上的列补。
    """
    try:
        data = json.loads(row.payload or "{}")
    except json.JSONDecodeError:
        data = {}
    data.setdefault("id", row.id)
    data.setdefault("status", row.status)
    return data


async def _rows(session: AsyncSession, resource: str, limit: int = 200):
    """按资源类型取一批记录，先按排序号升序、再按 id 倒序。"""
    return (
        (
            await session.execute(
                select(DashboardResource)
                .where(DashboardResource.resource == resource)
                .order_by(DashboardResource.sort_no.asc(), DashboardResource.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def _add(session: AsyncSession, resource: str, payload: dict, name: str = "") -> DashboardResource:
    """新增一条资源记录。

    ``name`` 列用于后台列表的检索与展示，优先取显式传入的值，
    否则依次退回载荷里的 title / name。``default=str`` 让无法序列化的值
    （如时间对象）退化成字符串，而不是让整个写入失败。
    """
    row = DashboardResource(
        resource=resource,
        name=(name or str(payload.get("title") or payload.get("name") or ""))[:256],
        status=int(payload.get("status", 0) or 0) if isinstance(payload.get("status"), int) else 0,
        payload=json.dumps(payload, ensure_ascii=False, default=str),
    )
    session.add(row)
    await session.flush()
    return row


def _customer_claims(authorization: str | None) -> dict:
    """解析支持门户侧的令牌声明。

    允许 ``customer`` 与 ``support`` 两种类型：前者是组件访客，
    后者是帮助中心的注册用户，两者都属于客户侧信任域，与员工令牌严格区分。
    """
    if not authorization:
        return {}
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return {}
    try:
        claims = jwt.decode(parts[1], settings.customer_session_secret, algorithms=["HS256"])
    except JWTError:
        return {}
    return claims if claims.get("type") in ("customer", "support") else {}


def _issue_token(customer_id: int, external_id: str = "") -> tuple[str, datetime]:
    """签发客户侧令牌，返回（令牌, 过期时间）。

    与员工令牌共用同一套 JWT 实现但用不同密钥，因此两边互不通用——
    这是防止越权的基本前提。
    """
    expires_at = datetime.now(UTC) + timedelta(
        minutes=settings.customer_session_ttl_minutes
    )
    token = jwt.encode(
        {
            "sub": str(customer_id),
            "customer_id": customer_id,
            "external_id": external_id,
            "type": "customer",
            "exp": expires_at,
        },
        settings.customer_session_secret,
        algorithm="HS256",
    )
    return token, expires_at


# ------------------------------------------------------------------ 门户配置
@router.get("/config", response_model=JsonResult)
async def support_config(session: AsyncSession = Depends(get_db)) -> JsonResult:
    rows = await _rows(session, "support-config", 1)
    config = _payload(rows[0]) if rows else {}
    return _ok(
        {
            "title": config.get("title", "帮助中心"),
            "logo": config.get("logo", ""),
            "theme": config.get("theme", {}),
            "locales": config.get("locales", ["zh-CN"]),
            "features": config.get(
                "features",
                {"docs": False, "community": False, "aiChat": True, "tickets": True},
            ),
        }
    )


@router.get("/ai-customer-service/user-token", response_model=JsonResult)
async def ai_customer_service_token(
    external_id: str = "",
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """为 AI 客服组件签发访客令牌。

    外部 id 会经访客映射表找到稳定的客户记录，因此关掉组件再打开，
    历史对话仍然接得上。

    找不到映射时会新建一个客户并记下映射关系。这一步不能省：
    不记映射的话，同一个访客每次进来都会变成新客户，对话历史等于永远丢失。
    """
    customer_id = 0
    if external_id:
        link = (
            await session.execute(
                select(DashboardResource).where(
                    DashboardResource.resource == "visitor",
                    DashboardResource.name == external_id[:256],
                )
            )
        ).scalars().first()
        if link is not None:
            customer_id = int(json.loads(link.payload or "{}").get("customerId", 0) or 0)
    if not customer_id:
        customer = Customer(name="访客", status=0)
        session.add(customer)
        await session.flush()
        customer_id = customer.id
        if external_id:
            await _add(
                session, "visitor", {"customerId": customer_id}, name=external_id[:256]
            )
    token, expires_at = _issue_token(customer_id, external_id)
    return _ok(
        {
            "accessToken": token,
            "expiresAt": expires_at.isoformat(),
            "customerId": customer_id,
        }
    )


# --------------------------------------------------------------- 身份与注册
@router.post("/auth/register", response_model=JsonResult)
async def support_register(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
    """帮助中心自助注册。

    同时创建两条记录：登录用的 ``User`` 与业务侧的 ``Customer``，并立刻签发客户令牌，
    注册即登录，省掉一次往返。

    注意密码用 bcrypt 哈希后存 ``password``，``password_salt`` 留空——
    bcrypt 的盐已经内嵌在哈希串里，再存一个独立盐字段只会造成"两份盐谁是准的"的困惑。
    """
    body = await _body(request)
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    nickname = str(body.get("nickname") or body.get("name") or email.split("@")[0] or "用户")
    if not email or len(password) < 6:
        return _err(ErrorCode.INVALID_PARAM, "email and password (>=6) required")
    existing = (
        await session.execute(select(User).where(User.username == email))
    ).scalars().first()
    if existing is not None:
        return _err(ErrorCode.INVALID_PARAM, "email already registered")
    user = User(
        username=email,
        nickname=nickname[:128],
        email=email,
        password=hash_password(password),
        password_salt="",
        user_type="customer",
        status=0,
    )
    session.add(user)
    await session.flush()

    customer = Customer(
        user_id=user.id,
        name=nickname[:128],
        primary_email=email,
        status=0,
    )
    session.add(customer)
    await session.flush()

    token, expires_at = _issue_token(customer.id, external_id=email)
    return _ok(
        {
            "accessToken": token,
            "expiresAt": expires_at.isoformat(),
            "userId": user.id,
            "customerId": customer.id,
            "nickname": user.nickname,
        }
    )


@router.get("/me", response_model=JsonResult)
async def support_me(
    authorization: str | None = Header(None),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    claims = _customer_claims(authorization)
    customer_id = claims.get("customer_id")
    if not customer_id:
        return _err(ErrorCode.UNAUTHORIZED, "Not logged in")
    customer = await session.get(Customer, int(customer_id))
    if customer is None:
        return _err(ErrorCode.NOT_FOUND, "Customer not found")
    return _ok(
        {
            "customerId": customer.id,
            "userId": customer.user_id,
            "name": customer.name,
            "email": customer.primary_email,
            "avatar": "",
        }
    )

