"""WebSocket 接口（``/api/ws/*``）。

实现是一个进程内的连接中枢：客户端加入某个"房间"（看板 / 通知 / 访客通道），
维持心跳，往房间里发布的消息会扇出给该房间的所有成员。
坐席工作台与访客组件都靠它接收 ``message_created`` / ``notification`` 推送，
不必轮询。

关于单进程限制：房间表在内存里，多副本部署时每个进程只知道自己的连接。
开启 ``ws_redis_enabled`` 后，一次发布经 Redis 广播到所有副本，
再由各副本转发给本机房间——这是本项目"先能用、后能扩"的典型取舍。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()

# 心跳间隔。取 25 秒是因为常见反向代理的空闲断连阈值多为 30 秒或 60 秒，
# 25 秒能给网络抖动留出余量，又不至于把心跳发得太频繁。
HEARTBEAT_SECONDS = 25


class ConnectionHub:
    """房间 → 连接集合的映射表。

    所有对房间表的读写都走锁保护。锁只保护"取集合"这一瞬间，
    真正的网络发送是在锁外做的——否则一个慢客户端会把所有广播都卡住。
    """

    def __init__(self) -> None:
        self._rooms: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def join(self, room: str, ws: WebSocket) -> None:
        async with self._lock:
            self._rooms[room].add(ws)

    async def leave(self, room: str, ws: WebSocket) -> None:
        async with self._lock:
            self._rooms[room].discard(ws)

    async def broadcast(self, room: str, payload: dict) -> int:
        """把消息发给房间内所有连接，返回实际送达数。"""
        async with self._lock:
            # 先复制一份目标列表，在锁外发送：发送期间可能有新连接加入或断开。
            targets = list(self._rooms.get(room, ()))
        delivered = 0
        for ws in targets:
            try:
                await ws.send_text(json.dumps(payload, ensure_ascii=False))
                delivered += 1
            except Exception:  # noqa: BLE001 - 丢弃已断开的连接
                # 发送失败说明这个套接字已经死了，顺手清理，避免每次广播都白试一次。
                await self.leave(room, ws)
        return delivered

    def room_size(self, room: str) -> int:
        return len(self._rooms.get(room, ()))

    async def publish(self, room: str, payload: dict) -> int:
        """把一帧扇出到所有副本，Redis 不可用时退回本机广播。

        开启 ``ws_redis_enabled`` 时，一次发布能到达所有 API 进程
        （以及独立的 outbox 工作进程）——订阅端由 ``start_redis_fanout`` 启动，
        收到后再转发进各进程自己的本地房间。没开 Redis 时，单副本部署下
        本机广播行为仍然正确。

        返回 1 表示"已交给 Redis"，因为真实连接数只有接收端才知道；
        返回的是本机送达数则说明走的是本地路径。调用方不要把这两个数直接比较。
        """
        from kf_agent.config import settings

        if settings.ws_redis_enabled:
            try:
                await self._publish_redis(room, payload)
                return 1  # 真实套接字数只有在接收侧才知道
            except Exception:  # noqa: BLE001 - Redis 挂了也要能本地送达，比完全不通强
                pass
        return await self.broadcast(room, payload)

    @staticmethod
    async def _publish_redis(room: str, payload: dict) -> None:
        """把"房间 + 载荷"打包成一帧发到 Redis 频道。"""
        from kf_agent.config import settings
        from kf_agent.infra.redis import get_redis

        frame = json.dumps({"room": room, "payload": payload}, ensure_ascii=False)
        await get_redis().publish(settings.ws_redis_channel, frame)


hub = ConnectionHub()


async def redis_fanout_loop(stop: asyncio.Event | None = None) -> None:
    """订阅 Redis 频道，把收到的帧转发进本进程的本地房间（每副本一个循环）。

    这是一个必须"永远活着"的循环：Redis 重启、网络闪断都会让订阅断开，
    因此用指数退避（1 秒起、封顶 30 秒）不断重连。订阅一旦建立就重置退避，
    避免偶发断连把间隔永久推到 30 秒。
    """
    from kf_agent.config import settings

    if not settings.ws_redis_enabled:
        return
    backoff = 1.0
    while stop is None or not stop.is_set():
        try:
            from kf_agent.infra.redis import get_redis

            pubsub = get_redis().pubsub()
            await pubsub.subscribe(settings.ws_redis_channel)
            backoff = 1.0
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    data = json.loads(message.get("data") or "{}")
                except (TypeError, json.JSONDecodeError):
                    # 频道里可能有别的进程发布的非本系统帧，跳过即可。
                    continue
                await hub.broadcast(
                    str(data.get("room") or "dashboard"), data.get("payload") or {}
                )
                if stop is not None and stop.is_set():
                    break
        except asyncio.CancelledError:
            # 取消是正常关闭流程，必须原样抛出，不能当成异常吞掉。
            raise
        except Exception:  # noqa: BLE001 - 断线重连
            if stop is not None and stop.is_set():
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)


MESSAGE_CREATED = "message.created"


def _room(conversation_id: int) -> str:
    """访客套接字的房间名。

    ``/api/ws/open`` 在客户端传了 ``?conversationId=`` 时加入 ``conversation:<id>``，
    否则加入共享的 ``open`` 房间——所以一次推送必须覆盖两种情况，
    才能触达到该会话的所有访客标签页。
    """
    return f"conversation:{conversation_id}"


async def publish_message_created(message: dict, *, customer_id: int = 0) -> int:
    """把已落库的消息推送给该会话的访客。

    前端 store 只在套接字上等消息：``sendImMessage`` 的返回值是客户自己那条，
    之后的所有消息（AI 回复、坐席回复）都以
    ``{type: "message.created", data: {...ImMessage}}`` 的形式到达。
    少了这次推送，AI 的答复就只是写进了数据库、客户永远看不见——
    这是历史上真实出过的故障。

    **投递范围严格限定**在会话房间与所属客户的房间，绝不推到共享的 ``open`` 房间：
    那会把 A 访客的消息泄露给同一渠道下的所有其他访客。
    """
    conversation_id = int(message.get("conversationId") or 0)
    payload = {
        "type": MESSAGE_CREATED,
        "topic": f"conversation.{conversation_id}",
        "data": {
            **message,
            "conversationId": conversation_id,
            "messageId": message.get("id") or 0,
            # 同时给两级字段：外层便于直接取用，内层 ``message`` 兼容旧版前端结构。
            "message": message,
        },
    }
    delivered = 0
    if conversation_id:
        delivered += await hub.publish(_room(conversation_id), payload)
    if customer_id:
        delivered += await hub.publish(customer_room(customer_id), payload)
    return delivered


def customer_room(customer_id: int) -> str:
    return f"customer:{int(customer_id)}"


def customer_id_from_token(token: str) -> int:
    """从令牌解析套接字声称的访客身份，令牌无效则返回 0。

    这里刻意用独立的密钥（``customer_session_secret``）而不是员工令牌的密钥：
    两条信任域必须隔离，客户令牌绝不能凭自己的签名去冒充员工身份。
    另外还校验 ``type == "customer"``，防止员工令牌被拿来当客户令牌用。
    """
    if not token:
        return 0
    from jose import JWTError, jwt

    from kf_agent.config import settings

    try:
        payload = jwt.decode(
            token, settings.customer_session_secret, algorithms=["HS256"]
        )
    except JWTError:
        return 0
    if payload.get("type") != "customer":
        return 0
    try:
        return int(payload.get("customer_id") or 0)
    except (TypeError, ValueError):
        return 0


async def _serve(ws: WebSocket, room: str) -> None:
    """所有 WebSocket 连接的统一处理循环。

    心跳机制是双向的：服务端在 ``HEARTBEAT_SECONDS`` 内收不到任何客户端数据就主动
    发一个 ``ping``；客户端回 ``pong`` 则继续等。这样既能让服务端及时发现死连接，
    也能防止中间代理因长时间无流量而掐断连接。
    """
    await ws.accept()
    await hub.join(room, ws)
    await ws.send_text(
        json.dumps({"type": "connected", "room": room, "ts": int(time.time() * 1000)})
    )
    # 加入后广播一次在线人数，让房间里已有的成员知道有人来了。
    await hub.broadcast(room, {"type": "presence", "room": room, "size": hub.room_size(room)})
    try:
        while True:
            try:
                raw = await asyncio.wait_for(ws.receive_text(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                # 静默超时：发心跳探活，而不是直接断开。
                await ws.send_text(json.dumps({"type": "ping", "ts": int(time.time() * 1000)}))
                continue
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                # 允许客户端发裸文本，包成标准结构继续处理。
                message = {"type": "message", "content": raw}
            if message.get("type") == "pong":
                continue
            if message.get("type") == "ping":
                await ws.send_text(json.dumps({"type": "pong", "ts": int(time.time() * 1000)}))
                continue
            # 客户端消息只在**自己所在的房间**内广播。曾经允许客户端用
            # ``room`` 字段指定任意目标房间（"跨房间协作"），但没有任何前端
            # 用到它，反而让一个匿名访客套接字能把帧注入 dashboard/notification
            # 等员工房间——已移除。
            await hub.broadcast(room, message)
    except WebSocketDisconnect:
        # 客户端正常断开，无需记录异常。
        pass
    except Exception:  # noqa: BLE001
        # 其他异常（发送失败、协议错误）也只影响这一个连接，不向外抛。
        pass
    finally:
        # 无论怎么退出都要离开房间，否则房间集合会持续累积死连接，内存只增不减。
        await hub.leave(room, ws)


@router.websocket("/dashboard")
async def dashboard_ws(ws: WebSocket) -> None:
    """坐席工作台的主通道，接收会话与消息变更。"""
    await _serve(ws, "dashboard")


@router.websocket("/dashboard/notification")
async def dashboard_notification_ws(ws: WebSocket) -> None:
    """看板通知通道（未读提醒、系统消息）。"""
    await _serve(ws, "notification")


@router.websocket("/open")
async def open_ws(ws: WebSocket) -> None:
    """访客通道。

    访客组件用 ``?channelId=&customerSessionToken=`` 连接，且**不会按会话重连**，
    所以房间按访客身份来定——否则会话级推送永远到不了它面前。

    房间选择（安全收紧后）：

    - 携带有效访客令牌 → 加入 ``customer:<id>`` 房间；此时若显式传了
      ``conversationId``，则校验该会话确实属于这个客户后才加入
      ``conversation:<id>`` 房间。
    - 没有令牌或令牌无效 → 只能进共享的 ``open`` 兜底房间（收不到任何
      定向推送）。曾经任何匿名连接都能用 ``?conversationId=<任意id>`` 加入
      任意会话房间窃听，已堵死。
    """
    conversation_id_param = ws.query_params.get("conversationId") or ""
    customer_id = customer_id_from_token(
        ws.query_params.get("customerSessionToken")
        or ws.query_params.get("accessToken")
        or ""
    )
    room = "open"
    if customer_id:
        room = customer_room(customer_id)
        if conversation_id_param.isdigit():
            from kf_agent.infra.db import get_db_session
            from kf_agent.models.conversation import Conversation

            async with get_db_session() as session:
                conv = await session.get(Conversation, int(conversation_id_param))
            if conv is not None and int(conv.customer_id or 0) == customer_id:
                room = _room(int(conversation_id_param))
    await _serve(ws, room)
