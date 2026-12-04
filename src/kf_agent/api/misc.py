"""公开杂项接口：应用配置、头像、渠道组件配置。

这些接口大多**不需要登录**（访客组件也要用），因此这里只暴露展示所需的
非敏感字段。任何涉及凭据、密钥、内部地址的配置都不允许出现在响应里。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.infra.db import get_db
from kf_agent.models.channel import Channel
from kf_agent.schemas.common import JsonResult

router = APIRouter()

# 头像底色候选。固定一组而不是随机生成，是为了保证对比度经过人工确认——
# 随机十六进制色很容易生成白字看不清的底色。
_PALETTE = ("#4E7CF6", "#16A34A", "#EA580C", "#9333EA", "#0EA5E9", "#DC2626")


def _initials(name: str) -> str:
    """取名字前两个字作为头像文字，空名用问号兜底。"""
    name = (name or "?").strip()
    return name[:2].upper() if name else "?"


def _avatar_svg(name: str) -> str:
    """生成一张带姓名字母的 SVG 头像。

    用名字哈希取色，保证同一个人每次拿到的头像颜色一致——
    颜色如果随机，用户会以为换了个头像。
    """
    color = _PALETTE[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(_PALETTE)]
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 96 96">'
        f'<rect width="96" height="96" rx="48" fill="{color}"/>'
        '<text x="48" y="58" font-family="Helvetica,Arial,sans-serif" font-size="34" '
        f'fill="#ffffff" text-anchor="middle">{_initials(name)}</text></svg>'
    )


@router.get("/config", response_model=JsonResult)
async def public_config() -> JsonResult:
    """前端启动时读取的公开配置（功能开关、上传限制、语言列表）。

    硬编码在代码里而不是读配置项，是因为这些是"前端能不能渲染某个模块"的
    静态契约，改动要跟前端发布同步，不适合做成可运行时热改的开关。
    """
    return JsonResult(
        data={
            "appName": "kf-agent",
            "version": "0.1.0",
            "environment": settings.environment,
            "features": {
                "aiChat": True,
                "workflow": True,
                "knowledge": True,
                "community": True,
                "tickets": True,
            },
            "upload": {"maxSizeMb": 20, "imageTypes": ["png", "jpg", "jpeg", "webp"]},
            "locales": ["zh-CN", "en-US"],
        }
    )


@router.get("/avatar/user/{user_id}")
async def avatar_user(user_id: int, session: AsyncSession = Depends(get_db)) -> Response:
    """按用户生成头像。用户不存在时用 id 生成，保证前端不会拿到 404 破图。"""
    from kf_agent.models.user import User

    user = await session.get(User, user_id)
    name = (user.nickname or user.username) if user else str(user_id)
    return Response(content=_avatar_svg(name), media_type="image/svg+xml")


@router.get("/avatar/agent/{agent_profile_id}")
async def avatar_agent(agent_profile_id: int, session: AsyncSession = Depends(get_db)) -> Response:
    """按智能体生成头像，兜底逻辑同上。"""
    from kf_agent.models.agent import AIAgent

    agent = await session.get(AIAgent, agent_profile_id)
    name = agent.name if agent else str(agent_profile_id)
    return Response(content=_avatar_svg(name), media_type="image/svg+xml")


@router.get("/channel/config", response_model=JsonResult)
@router.post("/channel/config", response_model=JsonResult)
async def channel_config(
    request: Request, session: AsyncSession = Depends(get_db)
) -> JsonResult:
    """访客组件启动时读取的渠道配置（欢迎语、主题、位置、宽度）。

    同时支持 GET 与 POST：不同版本的组件用不同方法，两个都支持能省掉
    一次前端发版才能修的问题。
    """
    channel_key = request.query_params.get("channelId") or request.query_params.get("id")
    body: dict[str, Any] = {}
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        channel_key = channel_key or str(body.get("channelId") or body.get("id") or "")

    channel = None
    if channel_key:
        # 先按数字主键找，再按业务编码找，兼容两种前端传法。
        if channel_key.isdigit():
            channel = await session.get(Channel, int(channel_key))
        if channel is None:
            channel = (
                await session.execute(
                    select(Channel).where(Channel.channel_id == channel_key)
                )
            ).scalars().first()
    if channel is None:
        # 实在找不到就取任意一条：组件至少要能渲染出默认外观，
        # 而不是因为配置缺失整个聊天框都出不来。
        channel = (await session.execute(select(Channel).limit(1))).scalars().first()
    if channel is None:
        return JsonResult(data={"channelId": None, "welcome": "", "theme": {}})

    try:
        config = json.loads(channel.config_json or "{}")
    except json.JSONDecodeError:
        config = {}
    if not isinstance(config, dict):
        config = {}
    theme = config.get("theme") if isinstance(config.get("theme"), dict) else {}
    return JsonResult(
        data={
            "id": channel.id,
            "channelId": channel.channel_id,
            "name": channel.name,
            "type": channel.channel_type,
            "aiAgentId": channel.ai_agent_id,
            "welcome": config.get("welcome", "您好，有什么可以帮您？"),
            "theme": theme,
            # ``agent-desk-sdk.ts`` 只会从 data 里合并 title/subtitle/themeColor/
            # position/width 这五个字段。早期漏了它们，导致不管渠道怎么配，
            # 组件标题栏和气泡颜色始终是默认值——配置页改了看起来完全没生效。
            "title": config.get("title") or channel.name,
            "subtitle": config.get("subtitle", ""),
            "themeColor": config.get("themeColor") or theme.get("color", ""),
            "position": config.get("position", "right-bottom"),
            "width": config.get("width", ""),
        }
    )

