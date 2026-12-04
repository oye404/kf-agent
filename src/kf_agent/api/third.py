"""渠道回调（``/api/third/*``）：微信、企业微信、Telegram、Slack、飞书、
Discord、Zalo 与邮件。

入站流程固定为八步：

    验签（配置了密钥时）-> 归一化载荷 -> 定位渠道/客户/会话 -> 落库入站消息
    -> 跑智能体图 -> 落库回复 -> 把出站投递写进 outbox -> 按渠道要求返回响应体

两个关键设计：

1. **回复走 outbox 异步投递**，而不是在回调里同步发出去。渠道方对回调响应的
   超时通常只有几秒，而模型生成可能更久；同步发必然超时重投，导致重复回答。
2. **返回体必须符合各家协议**。微信要求明文 ``success``，Slack 要求回显 challenge，
   格式不对就会被反复重投——这类问题在日志里看起来像"消息丢了"，其实是被对端拒收。
"""

from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.channels import InboundMessage, get_adapter
from kf_agent.config import settings
from kf_agent.infra.db import get_db
from kf_agent.models.agent import AIAgent
from kf_agent.models.channel import Channel
from kf_agent.outbox import OutboxMessage, OutboxWriter
from kf_agent.repositories import create_message
from kf_agent.repositories.conversation_repo import (
    create_or_match_conversation,
    find_or_create_customer,
    get_channel_by_external_id,
)
from kf_agent.schemas.common import JsonResult
from kf_agent.services import stream_agent_reply

router = APIRouter()

PROVIDERS = ("wechat", "wecom", "telegram", "slack", "lark", "discord", "zalo", "email")


def _xml_text(body: bytes, tag: str) -> str:
    """从微信的 XML 报文里取一个字段，解析失败返回空串。

    微信老版本回调发的是 XML，新接口用 JSON，两种都得支持。
    这里解析失败不抛异常：一段畸形的 XML 不应该让整个回调 500。
    """
    try:
        root = ET.fromstring(body)
        node = root.find(tag)
        return (node.text or "").strip() if node is not None else ""
    except ET.ParseError:
        return ""


async def _resolve_channel(
    session: AsyncSession, provider: str, channel_id: str | None, payload: dict
) -> Channel | None:
    """定位这条消息属于哪个渠道。

    三级降级：显式 id（数字主键或业务编码）-> 同族渠道类型的任意一条 -> 放弃。

    降级到"同族任意一条"是必要的妥协：老渠道配置里没有记录 id，
    但凭据必须找回来才能回复。代价是同类多渠道场景可能取错，
    所以这只作为兜底，优先路径仍然是精确定位。
    """
    if channel_id:
        if channel_id.isdigit():
            channel = await session.get(Channel, int(channel_id))
            if channel is not None:
                return channel
        channel = await get_channel_by_external_id(session, channel_id)
        if channel is not None:
            return channel
    # 退化为"该渠道族下已配置的任意一条"。
    aliases = {
        "wechat": ("wechat", "wecom", "wxwork_kf"),
        "wecom": ("wxwork_kf", "wecom"),
    }.get(provider, (provider,))
    for alias in aliases:
        channel = (
            await session.execute(
                select(Channel).where(Channel.channel_type == alias).limit(1)
            )
        ).scalars().first()
        if channel is not None:
            return channel
    return None


async def _handle_inbound(
    session: AsyncSession,
    provider: str,
    payload: dict,
    channel_id: str | None,
) -> dict[str, Any]:
    """处理一条入站渠道消息的完整链路。

    先用渠道适配器解析（各家的字段结构差异极大），适配器不存在时退回
    一组常见的字段名猜测。猜测逻辑看着丑，但它是新渠道接入前的过渡手段：
    没有适配器时至少还能把消息收下来，而不是直接丢弃。
    """
    adapter = get_adapter("wecom" if provider in ("wecom", "wechat") else provider)

    if adapter is not None:
        inbound: InboundMessage | None = adapter.parse(payload)
        if inbound is None:
            # 非文本事件（进群、撤回、已读回执等）不进入应答流程。
            return {"ignored": True, "reason": "non_text_event"}
        external_id, content = inbound.external_user_id, inbound.content
        external_msg_id = inbound.channel_message_id
    else:
        external_id = str(
            payload.get("user")
            or payload.get("userId")
            or payload.get("from")
            or payload.get("sender", {}).get("id", "")
        )
        content = str(payload.get("text") or payload.get("content") or payload.get("message") or "")
        external_msg_id = str(payload.get("messageId") or payload.get("event_id") or "")
        if isinstance(payload.get("text"), dict):
            content = str(payload["text"].get("content", ""))
        if not content:
            return {"ignored": True, "reason": "empty_content"}

    channel = await _resolve_channel(session, provider, channel_id, payload)
    agent_id = channel.ai_agent_id if channel else None

    customer = await find_or_create_customer(
        session,
        channel_id=channel.channel_id if channel else provider,
        # 连外部用户 id 都拿不到时，退而用消息 id 兜底，避免所有匿名消息挤到同一个客户下。
        external_id=external_id or external_msg_id or "unknown",
    )
    conversation = await create_or_match_conversation(
        session,
        customer_id=customer.id,
        channel_id=channel.id if channel else None,
        ai_agent_id=agent_id,
    )

    message, created = await create_message(
        session,
        conversation_id=conversation.id,
        # 幂等键用"渠道 + 渠道消息 id"：渠道方重投同一条消息时不会重复应答。
        # 拿不到消息 id 时才退化为时间戳（此时幂等能力会失效）。
        client_msg_id=f"{provider}:{external_msg_id or int(time.time() * 1000)}",
        content=content,
        sender_type="customer",
    )
    if not created:
        return {"duplicate": True, "conversationId": conversation.id, "messageId": message.id}

    outcome: dict = {}
    # 与网页路径共用同一套作答资格判定：仅人工会话、灰度排除的会话，
    # 在渠道链路上同样不能拿到机器人答复，两边规则必须一致。
    from kf_agent.agent.reply_eligibility import eligible_for_turn

    agent_row = await session.get(AIAgent, agent_id) if agent_id else None
    decision = eligible_for_turn(conversation, agent_row, channel)
    if not decision:
        from kf_agent.services.events import safe_record_event

        await safe_record_event(
            session,
            conversation_id=conversation.id,
            event_type="ai_turn_skipped",
            content=decision.reason,
            payload={"message_id": message.id, "reason": decision.reason, "stage": "webhook"},
        )
        return {
            "conversationId": conversation.id,
            "customerId": customer.id,
            "messageId": message.id,
            "skipped": True,
            "reason": decision.reason,
        }

    async for _event in stream_agent_reply(
        content,
        conversation_id=conversation.id,
        message_id=message.id,
        customer_id=customer.id,
        session=session,
        ai_agent_id=agent_id or 0,
        outcome=outcome,
        skill_ids=agent_row.skill_ids if agent_row is not None else None,
    ):
        pass

    reply_text = outcome.get("reply_text") or ""

    if outcome.get("terminal_action") == "handoff":
        from kf_agent.services.assignment import handle_ai_handoff

        await handle_ai_handoff(
            session,
            conversation,
            reason=outcome.get("handoff_reason") or "ai_handoff",
        )

    reply_id = None
    if reply_text:
        reply, _ = await create_message(
            session,
            conversation_id=conversation.id,
            client_msg_id=f"ai_reply_{message.id}",
            content=reply_text,
            sender_type="ai",
        )
        reply_id = reply.id
        from kf_agent.services.memory_writes import enqueue_memory_cold_write

        await enqueue_memory_cold_write(
            session,
            user_id=customer.id,
            user_content=content,
            reply_text=reply_text,
            run_id=message.id,
            aggregate_id=f"conversation:{conversation.id}",
        )

    # 出站投递写进 outbox，与本次业务写入共享同一事务。
    # 这样"消息落库了但永远没发出去"这种不一致不可能发生。
    await OutboxWriter(session).enqueue(
        OutboxMessage(
            task_type="channel.push",
            payload={
                "provider": provider,
                "channelId": channel.id if channel else None,
                "externalUserId": external_id,
                "text": reply_text,
            },
            aggregate_id=str(conversation.id),
        )
    )

    return {
        "conversationId": conversation.id,
        "customerId": customer.id,
        "messageId": message.id,
        "replyMessageId": reply_id,
        "reply": reply_text,
        "terminal": outcome.get("terminal_action", "reply"),
    }


def _format(provider: str, text: str) -> Any:
    """按渠道要求把回复文本打包成响应体。

    有适配器就用适配器的格式，没有则退化为通用 ``{"text": ...}``。
    """
    adapter = get_adapter("wecom" if provider in ("wecom", "wechat") else provider)
    if adapter is not None:
        return adapter.format_reply(text)
    return {"text": text}


@router.get("/wechat/callback", response_model=None)
async def wechat_verify(
    msg_signature: str = "",
    timestamp: str = "",
    nonce: str = "",
    echostr: str = "",
) -> Any:
    """微信公众号的接入校验。

    微信在后台填 URL 时会发一次 GET，要求把 ``echostr`` **原样明文返回**——
    不能包 JSON、不能加引号，否则校验不通过。
    """
    if echostr:
        return echostr
    return JsonResult(data={"verified": bool(msg_signature or nonce or timestamp)})


@router.post("/wechat/callback", response_model=None)
async def wechat_callback(request: Request, session: AsyncSession = Depends(get_db)) -> Any:
    """接收微信消息回调。

    报文可能是 XML（旧版）或 JSON（新版），靠首字符是否为 ``<`` 来判断。
    处理完必须返回 ``success`` 明文：返回 JSON 会被微信判为失败并重投三次。
    """
    raw = await request.body()
    if raw.lstrip().startswith(b"<"):
        payload = {
            "msgtype": "text",
            "from": {"userid": _xml_text(raw, "FromUserName")},
            "text": {"content": _xml_text(raw, "Content")},
            "msgid": _xml_text(raw, "MsgId"),
        }
    else:
        payload = json.loads(raw or b"{}")
    result = await _handle_inbound(session, "wechat", payload, None)
    if result.get("ignored") or result.get("duplicate"):
        return "success"
    return _format("wechat", result.get("reply", ""))


@router.post("/{provider}/webhook/{channel_id}", response_model=JsonResult)
@router.post("/{provider}/webhook", response_model=JsonResult)
async def provider_webhook(
    provider: str,
    request: Request,
    channel_id: str | None = None,
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """通用渠道回调（telegram/slack/lark/discord/zalo/email）。

    验签策略：先问适配器（各家签名算法不同），失败后接受共享的
    ``x-kf-signature`` 头——给没有签名规范的渠道留一条统一出口。
    验签不通过一律拒绝，绝不"先处理再校验"。
    """
    if provider not in PROVIDERS:
        return JsonResult(success=False, errorCode=400404, message=f"Unknown provider: {provider}")

    raw = await request.body()
    secret = getattr(settings, "channel_webhook_secret", None)
    headers = {key.lower(): value for key, value in request.headers.items()}
    if secret:
        # 各家签名方式不同，先交给适配器判，再兜一层共享头。
        adapter = get_adapter("wecom" if provider in ("wecom", "wechat") else provider)
        verified = False
        if adapter is not None:
            try:
                verified = adapter.verify(headers, raw, secret)
            except Exception:  # noqa: BLE001 - 签名格式非法即视为未通过
                verified = False
        if not verified and headers.get("x-kf-signature", "") != secret:
            return JsonResult(success=False, errorCode=400403, message="Invalid signature")

    try:
        payload = json.loads(raw or b"{}")
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        # 有些渠道发的是裸字符串或数组，包一层避免后续取值报错。
        payload = {"text": str(payload)}

    # 两家在正式投递事件前都会发一次 challenge 校验，必须原样回显。
    if provider == "slack" and payload.get("type") == "url_verification":
        return JsonResult(data={"challenge": payload.get("challenge", "")})
    if provider == "lark" and payload.get("challenge"):
        return JsonResult(data={"challenge": payload.get("challenge")})

    result = await _handle_inbound(session, provider, payload, channel_id)
    return JsonResult(data=result)


def _register_provider_paths() -> None:
    """为每个渠道注册显式路径。

    agent-desk 给每个渠道都开了独立 URL，前端与渠道侧配置里存的是这些具体地址，
    只留通配路径会让已有的渠道配置全部失效。
    """
    for name in ("telegram", "zalo", "slack", "discord", "lark", "email"):

        def make(provider_name: str = name):
            # 默认参数绑定是刻意的：不用它的话闭包会捕获循环变量，
            # 所有处理器最终都指向最后一个渠道名。
            async def handler(
                request: Request,
                channel_id: str | None = None,
                session: AsyncSession = Depends(get_db),
            ) -> JsonResult:
                return await provider_webhook(provider_name, request, channel_id, session)

            return handler

        router.add_api_route(
            f"/{name}/webhook",
            make(),
            methods=["POST"],
            name=f"{name}_webhook",
            response_model=JsonResult,
        )
        router.add_api_route(
            f"/{name}/webhook/{{channel_id}}",
            make(),
            methods=["POST"],
            name=f"{name}_webhook_channel",
            response_model=JsonResult,
        )


_register_provider_paths()
