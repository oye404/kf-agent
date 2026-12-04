"""访客侧鉴权依赖：把客户令牌校验收口到一个模块。

背景：``/api/message/*`` 与 ``/api/conversation/*`` 的大部分端点曾经**完全不做
鉴权**——任何人都能读任意会话的完整聊天记录、以任意客户身份发消息触发付费
AI 轮次、甚至未授权批准 HITL 检查点执行工具。这是公网部署的硬阻断项。

前端（``web/lib/api/im.ts``）其实一直在这些请求上带
``Authorization: Bearer <访客令牌>``，``/api/ws/open`` 也带
``customerSessionToken``——所以本模块只是让后端"开始看它一直收到的那个令牌"，
对前端是透明的。

约定：

- 访客令牌是 HS256 JWT，密钥是 ``customer_session_secret``，与员工令牌
  （``auth_secret_key``）分属两条信任域，互相不可冒充。
- 令牌必须带 ``type == "customer"``，防止员工令牌被拿来当客户令牌用。
- 鉴权失败抛 :class:`VisitorUnauthorized`，由 ``main.create_app`` 注册的
  异常处理器统一转成 ``JsonResult``（HTTP 200 + ``errorCode=100401``）。
  用 100401 而不是员工侧的 3000/3002：前端对后两者会清空员工会话并跳
  登录页，访客端点绝不能触发那套逻辑。
- 会话归属校验（:func:`conversation_for_customer`）把"存在"与"属于你"
  合并成同一个 NOT_FOUND，不给攻击者枚举会话 id 的信号。
"""

from __future__ import annotations

from typing import Any

from fastapi import Header
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.models.conversation import Conversation


class VisitorUnauthorizedError(Exception):
    """访客令牌缺失或无效。异常处理器会转成 100401 的 JsonResult。"""


VisitorUnauthorized = VisitorUnauthorizedError  # 向后兼容的历史别名


def decode_customer_token(token: str) -> dict[str, Any]:
    """校验并解析访客令牌，任何不满足都返回空字典。"""
    if not token:
        return {}
    try:
        payload = jwt.decode(
            token, settings.customer_session_secret, algorithms=["HS256"]
        )
    except JWTError:
        return {}
    return payload if payload.get("type") == "customer" else {}


def customer_claims_from_authorization(authorization: str | None) -> dict[str, Any]:
    """从 ``Authorization: Bearer`` 头解析访客声明。"""
    if not authorization:
        return {}
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return {}
    return decode_customer_token(parts[1])


async def require_customer(
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    """FastAPI 依赖：要求请求携带有效的访客令牌，否则 100401。

    用法：``claims: dict = Depends(require_customer)``。
    """
    claims = customer_claims_from_authorization(authorization)
    if not claims.get("customer_id"):
        raise VisitorUnauthorized()
    return claims


async def conversation_for_customer(
    session: AsyncSession,
    conversation_id: int,
    claims: dict[str, Any],
) -> Conversation | None:
    """取会话并校验归属：会话不存在或**不属于该访客**都返回 None。

    调用方对 None 统一返回 NOT_FOUND——不区分"不存在"与"不是你的"，
    避免会话 id 枚举。
    """
    if not conversation_id:
        return None
    conv = await session.get(Conversation, int(conversation_id))
    if conv is None:
        return None
    if int(conv.customer_id or 0) != int(claims.get("customer_id") or 0):
        return None
    return conv
