"""消息接口：发送、列表、已读、人工确认（HITL）与附件上传。

发送路径的设计要点：客户消息以客户端消息 id 做幂等落库，**回复走带外通道**——
AI 的答复写进数据库后，通过访客的 WebSocket 以 ``message.created`` 事件推送出去，
与前端 ``web/lib/api/im.ts`` 的约定一致。

之所以不用同步 SSE 返回答复：一旦把"生成回复"挂在发送请求上，网络一断客户就永远
收不到那条已经生成好的答案。落库 + 推送的方式可以重连补拉，可靠性完全不同。
``/api/message/send_stream`` 保留了 SSE 形态，仅供服务端调用与调试。

人工确认的恢复也走同一条受治理的分发器：员工点"确认"后，待执行的工具调用会通过
``ToolDispatcher`` 真正执行，而不是绕过策略层直接调用工具函数。

安全边界：除 ``/send_stream``（员工调试专用）外，本文件所有端点都要求**有效的
访客令牌**（``api/visitor.require_customer``），且校验会话归属——令牌里的
customer_id 必须与目标会话一致。这里曾经完全不设防，是公网部署的硬阻断项。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Header, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.agent.hitl import HITLService
from kf_agent.agent.reply_eligibility import ReplyDecision, eligible_for_turn
from kf_agent.agent.turn_registry import TurnToken, turns
from kf_agent.api.visitor import (
    conversation_for_customer,
    require_customer,
)
from kf_agent.auth import decode_access_token
from kf_agent.config import settings
from kf_agent.infra.db import get_db
from kf_agent.infra.observability import score_trace
from kf_agent.llm.events import SSEEvent, sse_format
from kf_agent.models.agent import AgentRun, AIAgent
from kf_agent.models.channel import Channel
from kf_agent.models.conversation import Conversation
from kf_agent.models.message import Message
from kf_agent.models.resource_store import DashboardResource
from kf_agent.repositories import create_message, mark_read, message_to_dict
from kf_agent.schemas.api import (
    ConfirmRequest,
    MessageFeedbackRequest,
    SendMessageRequest,
)
from kf_agent.schemas.common import ErrorCode, JsonResult
from kf_agent.services import stream_agent_reply
from kf_agent.storage import safe_key
from kf_agent.tools import ToolContext, ToolDispatcher

logger = logging.getLogger(__name__)

router = APIRouter()

UPLOAD_DIR = Path(os.environ.get("KF_UPLOAD_DIR") or settings.upload_dir)


async def _body(request: Request) -> dict:
    """读取 JSON 请求体，非法或空体统一当空字典处理。

    这个接口的调用方是前端组件，偶尔会发空体（例如误触发）。
    为此返回 400 不如当"没传字段"处理，让后续的必填校验给出更准确的提示。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 空体或非法体等同于"没有字段"
        return {}
    return body if isinstance(body, dict) else {}


def _conversation_not_found() -> JsonResult:
    """归属校验失败的统一响应。

    "不存在"与"不是你的会话"返回同一个 NOT_FOUND，不给枚举会话 id 的信号。
    """
    return JsonResult(
        success=False, errorCode=ErrorCode.NOT_FOUND, message="Conversation not found"
    )


def require_staff_session(
    authorization: str | None = Header(None),
) -> dict:
    """员工令牌依赖，仅供 ``/send_stream`` 这类服务端调试端点使用。

    只校验 JWT 签名与过期（``decode_access_token``），不做登录会话吊销检查——
    调试端点接受这个弱化，换取不需要数据库依赖就能挂到路由上。
    生产环境真正的管理端请求仍走 ``middleware/auth`` 的完整校验。
    """
    if not authorization:
        from kf_agent.api.visitor import VisitorUnauthorized

        raise VisitorUnauthorized()
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        from kf_agent.api.visitor import VisitorUnauthorized

        raise VisitorUnauthorized()
    payload = decode_access_token(parts[1])
    if not payload:
        from kf_agent.api.visitor import VisitorUnauthorized

        raise VisitorUnauthorized()
    return payload


async def _reply_decision(
    session: AsyncSession,
    conversation: Conversation | None,
    agent: AIAgent | None = None,
) -> ReplyDecision:
    """判断该会话的**下一次** AI 轮次是否允许执行。

    调用方没传智能体与渠道时由这里补齐加载，这样 HTTP 处理器与后台任务
    问的是同一份数据、得出的也是同一个结论，不会出现"接口放行但后台跳过"。

    这里要查两次库，看起来可以在调用点复用，但刻意不这么做：
    判断的时机比省一次查询更重要——员工抢接可能正好发生在这两步之间。
    """
    if conversation is None:
        return ReplyDecision(False, "conversation_missing")
    if agent is None and conversation.ai_agent_id:
        agent = await session.get(AIAgent, conversation.ai_agent_id)
    channel = None
    if conversation.channel_id:
        channel = await session.get(Channel, conversation.channel_id)
    return eligible_for_turn(conversation, agent, channel)


async def _resume_checkpoint(
    session: AsyncSession,
    conversation_id: int,
    approved: bool,
    reason: str | None = None,
) -> dict | None:
    """应用一次人工确认决策：批准则执行待定工具，然后回一条结果消息。

    这个函数被两个入口共用——显式的 ``/confirm`` 接口，以及客户在聊天里直接回复
    "确认/取消"。共用是为了让客户不必依赖特殊 UI 才能完成确认：能用嘴说清的事，
    不该强制他去找按钮。

    注意批准路径里传了 ``confirmed=True``，这是"跳过再次挂起"的开关；
    不传的话分发器会认为还没确认，又挂起一次，形成死循环。
    """
    service = HITLService(session)
    result = await service.resume(conversation_id, approved, reason)
    if result is None:
        return None

    conversation = await session.get(Conversation, conversation_id)
    checkpoint_id = result["checkpoint_id"]

    if not approved:
        # 拒绝路径：只关掉检查点，不执行任何写操作。
        text = "好的，已取消该操作。如需其他帮助请告诉我。"
        reply, _ = await create_message(
            session,
            conversation_id=conversation_id,
            client_msg_id=f"hitl_cancel_{checkpoint_id}",
            content=text,
            sender_type="ai",
        )
        return {
            "resumed": True,
            "executed": False,
            "text": text,
            "messageId": reply.id,
            "checkpointId": checkpoint_id,
        }

    dispatcher = ToolDispatcher(session=session)
    execution = await dispatcher.execute(
        result["tool_name"],
        result.get("tool_args") or {},
        ToolContext(
            conversation_id=conversation_id,
            customer_id=conversation.customer_id if conversation else None,
            # 用检查点 id 作为幂等键：客户重复点确认、或前端重试，
            # 都不会把工单建两遍。
            idempotency_key=checkpoint_id,
            session=session,
        ),
        confirmed=True,  # 人工决策刚刚已记录，无需再挂起
    )

    if execution.ok:
        text = f"已执行 {result['tool_name']}。"
        data = execution.result if isinstance(execution.result, dict) else {}
        # 建单场景给出工单号，比"已执行"这种空话对客户有用得多。
        if data.get("ticketNo"):
            text = f"工单已创建，工单号 {data['ticketNo']}，我们会尽快为您处理。"
    else:
        text = f"操作未能完成：{execution.error or execution.status}。"
        data = {}

    reply, _ = await create_message(
        session,
        conversation_id=conversation_id,
        client_msg_id=f"hitl_result_{checkpoint_id}",
        content=text,
        sender_type="ai",
        payload=f'{{"tool":"{execution.tool}","status":"{execution.status}"}}',
    )
    return {
        "resumed": True,
        "executed": execution.ok,
        "tool": execution.tool,
        "status": execution.status,
        "result": execution.result,
        "text": text,
        "messageId": reply.id,
        "checkpointId": checkpoint_id,
    }


@router.post("/send", response_model=JsonResult)
async def send_message(
    req: SendMessageRequest,
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """落库客户消息，并异步生成答复。

    接口契约（见 ``web/lib/api/im.ts``）：请求体是小驼峰，响应就是落库后的
    ``ImMessage``；AI 的答复稍后通过 ``/api/ws/open`` 以 ``message.created`` 推送。

    历史踩坑记录：早先这里直接返回 SSE 流，结果前端组件解析失败、
    同时也从没收到过推送，用户看到的就是"发了消息没有任何反应"。
    ``/api/message/send_stream`` 才保留 SSE 变体，供服务端调试用。
    """
    conversation = await conversation_for_customer(session, req.conversation_id, claims)
    if conversation is None:
        return _conversation_not_found()
    msg, created = await create_message(
        session,
        conversation_id=req.conversation_id,
        client_msg_id=req.client_msg_id or f"anon_{uuid.uuid4().hex}",
        content=req.content,
        sender_type="customer",
        message_type=req.message_type,
        payload=req.payload,
    )
    await session.flush()
    if created:
        from kf_agent.api.metrics import messages_total

        messages_total.labels(sender_type="customer").inc()

    if not created:
        # 幂等重放：直接把已存在的那条返回，绝不再触发一轮 AI 生成。
        # 否则客户连点两次发送，就会收到两条内容几乎一样的回答。
        return JsonResult(data=message_to_dict(msg))

    from kf_agent.api.ws import publish_message_created

    await publish_message_created(
        message_to_dict(msg),
        customer_id=conversation.customer_id if conversation else 0,
    )
    decision = await _reply_decision(session, conversation)
    if not decision:
        # 三种情况会走到这里：员工已接手、会话已关闭、灰度分桶把该会话排除在外。
        # 客户消息照样落库并推送，只是机器人保持沉默。
        from kf_agent.api.metrics import ai_turns_total

        ai_turns_total.labels(result="skipped").inc()
        logger.info(
            "ai turn skipped conversation=%s message=%s reason=%s",
            req.conversation_id,
            msg.id,
            decision.reason,
        )
        from kf_agent.services.events import safe_record_event

        await safe_record_event(
            session,
            conversation_id=req.conversation_id,
            event_type="ai_turn_skipped",
            content=decision.reason,
            payload={"message_id": msg.id, "reason": decision.reason, "stage": "send"},
        )
        return JsonResult(data=message_to_dict(msg))
    # AI 轮次必须用独立会话：当前会话在响应返回后就被关闭了，
    # 后台任务继续用它写库会报"会话已关闭"。
    from kf_agent.api.metrics import ai_turns_total

    ai_turns_total.labels(result="started").inc()
    asyncio.create_task(_run_ai_turn_in_background(req.conversation_id, msg.id, req.content))
    return JsonResult(data=message_to_dict(msg))


async def _run_ai_turn_in_background(conversation_id: int, message_id: int, content: str) -> None:
    """在独立的数据库会话里跑完一轮 AI，并把答复推送出去。

    先到轮次登记表登记，这样员工抢接时能通过登记表取消这一轮；
    无论成功失败都要在 ``finally`` 里注销，否则登记表会永久残留一条"活跃轮次"，
    导致该会话后续的轮次互相取消。
    """
    from kf_agent.infra.db import get_db_session

    token = await turns.begin(conversation_id, message_id)
    try:
        async with get_db_session() as session:
            async for _event in _ai_turn(
                session,
                conversation_id=conversation_id,
                message_id=message_id,
                content=content,
                turn=token,
            ):
                pass
    except Exception:  # noqa: BLE001 - 后台轮次绝不能把事件循环带崩
        logger.exception("background AI turn failed for message %s", message_id)
    finally:
        await turns.finish(token)


@router.post("/send_stream")
async def send_message_stream(
    req: SendMessageRequest,
    _staff: dict = Depends(require_staff_session),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """``/send`` 的 SSE 变体，供服务端调用与调试（需要员工令牌）。"""
    msg, _created = await create_message(
        session,
        conversation_id=req.conversation_id,
        client_msg_id=req.client_msg_id or f"anon_{uuid.uuid4().hex}",
        content=req.content,
        sender_type="customer",
        message_type=req.message_type,
        payload=req.payload,
    )
    await session.flush()
    return StreamingResponse(
        _stream_turn(
            session,
            conversation_id=req.conversation_id,
            message_id=msg.id,
            content=req.content,
        ),
        media_type="text/event-stream",
    )


async def _stream_turn(session: AsyncSession, **kwargs) -> AsyncIterator[str]:
    """登记轮次后执行 ``_ai_turn``，结束时注销。

    包这一层的作用就一个：让"这一轮可以被取消"这件事对调用方透明。
    """
    token = await turns.begin(kwargs["conversation_id"], kwargs["message_id"])
    try:
        async for event in _ai_turn(session, turn=token, **kwargs):
            yield event
    finally:
        await turns.finish(token)


async def _ai_turn(
    session: AsyncSession,
    *,
    conversation_id: int,
    message_id: int,
    content: str,
    turn: TurnToken | None = None,
):
    """执行一轮 AI 应答的完整流程。

    顺序是刻意编排的，不可随意调整：

    1. 先做人工确认短路——客户回的是"确认/取消"时，必须优先于新的一轮推理，
       否则模型会把"确认"当成一句普通的客户发言去理解。
    2. 再复查一次作答资格。HTTP 处理器已经查过，但员工抢接可能正好发生在这两步之间，
       这一步是必要的二次确认。
    3. 检索（做不好就空着继续，不阻断）-> 工作流（坏了就当没配，不阻断）
       -> 智能体主循环 -> 落库 -> 推送。

    产出物是 SSE 事件流；JSON 版 ``/send`` 只把生成器排干，靠落库 + WebSocket
    推送来交付答复。
    """
    conversation = await session.get(Conversation, conversation_id)
    ai_agent_id = (conversation.ai_agent_id if conversation else None) or 0
    customer_id = conversation.customer_id if conversation else 0
    tool_policy = None
    agent_revision_id = 0
    knowledge_ids = None
    skill_ids = None
    allowed_mcp_tools = None
    agent = None
    if ai_agent_id:
        agent = await session.get(AIAgent, ai_agent_id)
        if agent is not None:
            # 这些配置一次性取出来往下传，避免图在多层调用里反复查同一个智能体。
            tool_policy = agent.tool_policy
            agent_revision_id = agent.published_revision_id or 0
            knowledge_ids = agent.knowledge_ids
            skill_ids = agent.skill_ids
            allowed_mcp_tools = agent.allowed_mcp_tools

    yield sse_format("accepted", {"message_id": message_id})

    def interrupted() -> bool:
        return turn is not None and turn.check()

    def yield_interrupted():
        # 中断也要发终止事件，否则调用方会一直等一个永远不会来的 DONE。
        return sse_format(
            SSEEvent.DONE,
            {"message_id": message_id, "interrupted": True, "reason": turn.reason if turn else ""},
        )

    # 会话内的确认回复优先于开启新一轮推理。
    decision = HITLService.parse_confirmation(content)
    if decision is not None:
        pending = await HITLService(session).get_pending(conversation_id)
        if pending is not None:
            resumed = await _resume_checkpoint(session, conversation_id, decision, content)
            if resumed is not None:
                yield sse_format(SSEEvent.TOKEN, {"content": resumed["text"]})
                await _push_reply(session, conversation_id, resumed.get("messageId"), customer_id)
                yield sse_format(
                    SSEEvent.DONE,
                    {
                        "message_id": message_id,
                        "hitl": True,
                        "approved": decision,
                        "executed": resumed.get("executed", False),
                    },
                )
                return

    # 以下逻辑都会产出机器人答复，因此必须确认会话仍允许 AI 作答。
    eligibility = await _reply_decision(session, conversation, agent)
    if not eligibility:
        logger.info(
            "ai turn skipped conversation=%s message=%s reason=%s",
            conversation_id,
            message_id,
            eligibility.reason,
        )
        from kf_agent.services.events import safe_record_event

        await safe_record_event(
            session,
            conversation_id=conversation_id,
            event_type="ai_turn_skipped",
            operator_type="system",
            content=eligibility.reason,
            payload={"message_id": message_id, "reason": eligibility.reason},
        )
        yield sse_format("skipped", {"message_id": message_id, "reason": eligibility.reason})
        return

    if interrupted():
        yield yield_interrupted()
        return

    evidence: list[dict] = []
    try:
        from kf_agent.knowledge import retrieve_for_agent

        evidence = await retrieve_for_agent(
            session,
            content,
            knowledge_ids=knowledge_ids,
        )
    except Exception:  # noqa: BLE001 - 检索是增强能力，失败也必须有答复
        evidence = []

    outcome: dict = {}
    workflow_run_id = 0
    if interrupted():
        yield yield_interrupted()
        return
    try:
        from kf_agent.workflow import execute_bound_workflow

        execution = await execute_bound_workflow(
            session,
            agent=agent,
            conversation_id=conversation_id,
            message_id=message_id,
            user_message=content,
        )
    except Exception:  # noqa: BLE001 - 工作流坏了不能连累整轮回复
        execution = None
    if execution is not None:
        workflow_run_id = execution.run_id
        outcome["workflow_run_id"] = workflow_run_id
        # 反向把运行 id 写回客户消息上：这样对话记录里每句话都能链到对应的执行审计。
        message = await session.get(Message, message_id)
        if message is not None:
            message.workflow_run_id = workflow_run_id
            await session.flush()

    async for event in stream_agent_reply(
        content,
        conversation_id=conversation_id,
        message_id=message_id,
        customer_id=customer_id or None,
        evidence=evidence,
        session=session,
        ai_agent_id=ai_agent_id,
        agent_revision_id=agent_revision_id,
        tool_policy=tool_policy,
        outcome=outcome,
        workflow_run_id=workflow_run_id,
        cancelled=turn.check if turn is not None else None,
        skill_ids=skill_ids,
        allowed_mcp_tools=allowed_mcp_tools,
    ):
        yield event

    if interrupted():
        # 图内部已经感知到中断，但这里再兜一次：
        # 绝不能把人工已经回答过的问题再存一条机器答复进去。
        yield yield_interrupted()
        return

    # AI 判定必须转人工：把会话切成人工服务并派给在线坐席（无人则进离线队列）。
    # 这是看板上"转人工"按钮的自动化对应物。
    if outcome.get("terminal_action") == "handoff" and conversation is not None:
        from kf_agent.services.assignment import handle_ai_handoff

        await handle_ai_handoff(
            session,
            conversation,
            reason=outcome.get("handoff_reason") or "ai_handoff",
        )

    reply_text = outcome.get("reply_text") or ""
    if not reply_text:
        # 转人工等终态下没有正文，属正常情况，不必落一条空消息。
        return
    reply, _ = await create_message(
        session,
        conversation_id=conversation_id,
        # 幂等键绑定客户消息 id：同一条客户消息只允许产出一条 AI 回复。
        client_msg_id=f"ai_reply_{message_id}",
        content=reply_text,
        sender_type="ai",
        message_type="text",
        payload=f'{{"terminal":"{outcome.get("terminal_action", "reply")}"}}',
        workflow_run_id=workflow_run_id or None,
    )
    if conversation is not None:
        conversation.ai_reply_rounds = (conversation.ai_reply_rounds or 0) + 1
    await session.flush()
    from kf_agent.services.memory_writes import enqueue_memory_cold_write

    # 长期记忆写入走 outbox 异步落库，不阻塞本轮响应。
    await enqueue_memory_cold_write(
        session,
        user_id=customer_id,
        user_content=content,
        reply_text=reply_text,
        run_id=message_id,
        aggregate_id=f"conversation:{conversation_id}",
    )
    await _push_reply(session, conversation_id, reply.id, customer_id)


async def _push_reply(
    session: AsyncSession, conversation_id: int, message_id: int | None, customer_id: int
) -> None:
    """把刚写入的非客户消息推给访客端套接字。

    这里重新查一次库并走 ``message_views`` 投影，而不是直接用内存里的对象：
    只有投影里才带发送者昵称等展示字段，前端才能正确渲染。
    """
    if not message_id:
        return
    from kf_agent.api.ws import publish_message_created
    from kf_agent.repositories import message_views

    message = await session.get(Message, message_id)
    if message is None:
        return
    views = await message_views(session, [message])
    await publish_message_created(views[0], customer_id=customer_id)


@router.get("/list", response_model=JsonResult)
async def list_messages_api(
    conversation_id: int = 0,
    cursor: int = 0,
    limit: int = 50,
    conversationId: int = 0,  # noqa: N803 - 前端组件传的是小驼峰
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """访客端的消息分页，返回 ``{results, cursor, hasMore}``，按时间正序。

    实现上先按 id 倒序多取一条来判断"还有没有更多"，再反转成正序返回。
    多取的那一条只是哨兵，不返回给前端。

    同时接受 ``conversation_id`` 与 ``conversationId`` 两种写法：
    前者是后端风格，后者是前端契约，两个都得支持才能兼容。
    """
    conv_id = conversation_id or conversationId
    if not conv_id:
        return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM,
                          message="conversationId required")
    if await conversation_for_customer(session, conv_id, claims) is None:
        return _conversation_not_found()
    stmt = select(Message).where(Message.conversation_id == conv_id)
    if cursor:
        # 游标是"上一页最早那条的 id"，用它往前翻更早的消息。
        stmt = stmt.where(Message.id < cursor)
    # 上限 200 是保护：无节制的 limit 会让一次请求拉出上万行，打爆序列化。
    limit = max(1, min(int(limit or 50), 200))
    rows = list(
        (await session.execute(stmt.order_by(Message.id.desc()).limit(limit + 1)))
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()
    from kf_agent.repositories import message_views

    results = await message_views(session, rows)
    return JsonResult(
        data={
            "results": results,
            "cursor": str(rows[0].id) if (rows and has_more) else "",
            "hasMore": has_more,
        }
    )


@router.post("/read", response_model=JsonResult)
async def mark_read_api(
    request: Request,
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """把访客侧的消息标记为已读（请求体为小驼峰）。

    两件事必须一起做：更新消息行的 ``read_at``（消息级已读），
    以及推进访客的已读游标（会话级未读计数依赖它）。只做前者的话，
    未读红点不会消失。
    """
    body = await _body(request)
    conversation_id = int(body.get("conversationId") or body.get("conversation_id") or 0)
    message_id = int(body.get("messageId") or body.get("message_id") or 0)
    if not conversation_id:
        return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM,
                          message="conversationId required")
    if await conversation_for_customer(session, conversation_id, claims) is None:
        return _conversation_not_found()
    count = await mark_read(session, conversation_id, message_id)
    from kf_agent.repositories.conversation_repo import upsert_read_cursor

    await upsert_read_cursor(session, conversation_id, "customer", message_id)
    return JsonResult(data={"updated": count})


@router.post("/confirm", response_model=JsonResult)
async def confirm_hitl(
    req: ConfirmRequest,
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """人工确认：恢复一个待处理的人工确认检查点。

    批准会真正执行待定的工具（仍然经过分发器的策略与幂等校验），
    并把结果记成一条 AI 消息；拒绝只关闭检查点，不产生任何业务副作用。

    只有会话归属的访客可以确认——这个端点曾经无鉴权，等于任何人都能批准
    任意会话的工具执行，是必须堵住的洞。
    """
    if await conversation_for_customer(session, req.conversation_id, claims) is None:
        return _conversation_not_found()
    resumed = await _resume_checkpoint(
        session, req.conversation_id, req.approved, req.reason
    )
    if resumed is None:
        # 409 语义：客户端认为有待确认的动作，但服务端已经没有待处理检查点了
        # （可能已过期、已被别处处理过）。这不是错误用法，而是要告知"没什么可确认的"。
        return JsonResult(
            success=False, code=300409, message="No pending confirmation",
            data={"resumed": False},
        )
    return JsonResult(
        data={
            "resumed": True,
            "executed": resumed.get("executed", False),
            "tool": resumed.get("tool"),
            "status": resumed.get("status"),
            "result": resumed.get("result"),
            "messageId": resumed.get("messageId"),
        }
    )


@router.post("/feedback", response_model=JsonResult)
async def submit_message_feedback(
    req: MessageFeedbackRequest,
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """客户对一条 AI 回复点"赞/踩"。

    反馈做两件事：① 落库成 ``quality-feedback``（供后台质量标注读取）；
    ② 写一条 Langfuse 数值分数 ``kf.user_feedback``，让真实反馈进入观测闭环，
    可按分数筛选链路、沉淀成评测数据集。评分尽力而为，绝不阻塞反馈落库。
    """
    if await conversation_for_customer(session, req.conversation_id, claims) is None:
        return _conversation_not_found()
    message = await session.get(Message, req.message_id)
    if message is None or message.conversation_id != req.conversation_id:
        return JsonResult(
            success=False,
            errorCode=ErrorCode.INVALID_PARAM,
            message="Message not found in this conversation",
        )

    # 找到这条回复对应的 agent run，用来关联 Langfuse 链路和后台质量标注。
    run = (
        await session.execute(
            select(AgentRun)
            .where(AgentRun.source_message_id == req.message_id)
            .order_by(AgentRun.id.desc())
            .limit(1)
        )
    ).scalars().first()
    run_id = run.id if run is not None else 0

    payload: dict[str, object] = {
        "messageId": req.message_id,
        "agentRunId": run_id,
        "rating": req.rating,
        "comment": req.comment or "",
    }
    name = f"run-{run_id}" if run_id else f"message-{req.message_id}"

    # 幂等：同一条消息只保留最新一次反馈，先查后更新而不是重复插入。
    existing = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == "quality-feedback",
                DashboardResource.name == name,
            )
        )
    ).scalars().first()
    if existing is None:
        session.add(
            DashboardResource(
                resource="quality-feedback",
                name=name,
                status=0,
                payload=json.dumps(payload, ensure_ascii=False),
            )
        )
    else:
        existing.payload = json.dumps(payload, ensure_ascii=False)
    await session.flush()

    # 评分尽力而为：从 agent run 的 trace_data 里取链路 id。
    score_value = 1.0 if req.rating == "like" else 0.0
    if run is not None and run.trace_data:
        try:
            trace_id = str(json.loads(run.trace_data).get("langfuseTraceId") or "")
        except (json.JSONDecodeError, TypeError):
            trace_id = ""
        if trace_id:
            score_trace(
                trace_id,
                "kf.user_feedback",
                score_value,
                comment=req.comment or f"user {req.rating}",
            )

    return JsonResult(data={"recorded": True, "messageId": req.message_id, "agentRunId": run_id})


def _allowed_extensions(kind: str) -> set[str]:
    raw = (
        settings.upload_image_extensions if kind == "image" else settings.upload_attachment_extensions
    )
    return {part.strip().lower().lstrip(".") for part in raw.split(",") if part.strip()}


async def _save_upload(file: UploadFile, kind: str) -> dict:
    """把上传内容存进配置的存储后端（本地磁盘或对象存储）。

    两道闸门：扩展名白名单挡住"任意文件托管"（曾经什么都能传，
    并从公开的 /uploads 服出），大小硬上限挡住内存打满。
    """
    from kf_agent.storage import get_storage

    suffix = Path(file.filename or "").suffix.lower()
    if suffix.lstrip(".") not in _allowed_extensions(kind):
        return {"error": "file type not allowed"}
    content = await file.read()
    if len(content) > settings.upload_max_bytes:
        return {"error": "file too large"}
    # 后缀截断到 10 字符：恶意文件名可能带超长后缀，越界写进存储键会有风险。
    try:
        key = safe_key(f"{kind}/{uuid.uuid4().hex}{suffix[:10]}")
    except ValueError:
        # 生成安全键失败时退到固定前缀，保证上传不至于整体失败。
        key = f"asset/{uuid.uuid4().hex}{suffix}"
    content_type = file.content_type or "application/octet-stream"
    try:
        stored = await get_storage().put(key, content, content_type)
    except Exception as exc:  # noqa: BLE001 - 需要把可读的错误返回给前端
        logger.warning("upload.storage_failed", extra={"error": str(exc)})
        return {"error": f"upload failed: {str(exc)[:160]}"}
    return {
        "url": stored.url,
        "storageKey": stored.key,
        "provider": stored.provider,
        "expiresAt": stored.expires_at.isoformat() if stored.expires_at else None,
        "fileName": file.filename,
        "size": stored.size,
        "contentType": content_type,
        "kind": kind,
    }


async def _asset_view(session: AsyncSession, data: dict, kind: str) -> dict:
    """保存上传元数据，并返回前端读取的 ``ImAsset`` 结构。

    元数据落在通用资源表里（``resource="asset"``），后续删除、统计、审计都按
    这张表走，不必为附件单开一张表。
    """
    import json

    from kf_agent.models.resource_store import DashboardResource

    url = data["url"]
    storage_key = data.get("storageKey") or Path(url).name
    payload = {
        # assetId 取存储键的文件名主干（即 uuid），稳定且不含随机后缀。
        "assetId": Path(storage_key).stem,
        "provider": data.get("provider") or "local",
        "storageKey": storage_key,
        "filename": data.get("fileName") or storage_key,
        "fileSize": int(data.get("size") or 0),
        "mimeType": data.get("contentType") or "application/octet-stream",
        "url": url,
        "kind": kind,
    }
    row = DashboardResource(
        resource="asset",
        name=payload["filename"][:256],
        status=0,
        payload=json.dumps(payload, ensure_ascii=False),
    )
    session.add(row)
    await session.flush()
    # 刷新是为了拿到数据库生成的 created_at / updated_at，下面要返回给前端。
    await session.refresh(row)
    return {
        "id": row.id,
        **payload,
        "status": 0,
        "createdAt": row.created_at.isoformat() if row.created_at else None,
        "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
        # 资源表没有记录创建人，这几个字段保持空值以满足前端结构要求。
        "createUserId": 0,
        "createUserName": "",
        "updateUserId": 0,
        "updateUserName": "",
    }


@router.post("/upload_attachment", response_model=JsonResult)
async def upload_attachment(
    file: UploadFile = File(...),
    conversationId: int = Form(0),  # noqa: N803 - 前端组件传的是小驼峰
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """上传聊天附件（要求会话归属）。"""
    if await conversation_for_customer(session, conversationId, claims) is None:
        return _conversation_not_found()
    data = await _save_upload(file, "attachment")
    if "error" in data:
        return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message=data["error"])
    return JsonResult(data=await _asset_view(session, data, "attachment"))


@router.post("/upload_image", response_model=JsonResult)
async def upload_image(
    file: UploadFile = File(...),
    conversationId: int = Form(0),  # noqa: N803 - 前端组件传的是小驼峰
    claims: dict = Depends(require_customer),
    session: AsyncSession = Depends(get_db),
) -> JsonResult:
    """上传聊天图片，额外返回一段内联预览。

    预览用 base64 直接内嵌在 JSON 里，而不是给个 URL 让前端再请求一次：
    图片刚上传完，前端要立刻显示缩略图，多一次往返会有明显的闪白。
    代价是响应体变大，所以只对图片接口这么做，附件接口不返回预览。
    """
    if await conversation_for_customer(session, conversationId, claims) is None:
        return _conversation_not_found()
    data = await _save_upload(file, "image")
    if "error" in data:
        return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message=data["error"])
    asset = await _asset_view(session, data, "image")
    from kf_agent.storage import get_storage

    raw = await get_storage().read(data.get("storageKey") or Path(data["url"]).name)
    asset["preview"] = (
        "data:" + data["contentType"] + ";base64," + base64.b64encode(raw).decode()
    )
    return JsonResult(data=asset)
