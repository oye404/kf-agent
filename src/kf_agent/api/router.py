"""路由汇总：拼出与 agent-desk 完全兼容的接口面。

这里按前缀分组挂载，路径风格与旧版保持一致——前端是从 agent-desk 直接复用的，
任何前缀或分组变化都会导致它大面积 404。

注意 ``/api/dashboard`` 是动态构建的（``build_dashboard_router``）：
通用 CRUD 路由与额外路由要合并在同一个前缀下注册，才能共享同一套鉴权中间件。
"""

from __future__ import annotations

from fastapi import APIRouter

from kf_agent.api import (
    auth,
    conversation,
    customer,
    dashboard_extra,
    health,
    message,
    misc,
    support,
    third,
    workflow,
    ws,
)
from kf_agent.api.dashboard_crud import build_dashboard_router

api_router = APIRouter()
api_router.include_router(health.router, tags=["health"])
api_router.include_router(misc.router, prefix="/api", tags=["misc"])
api_router.include_router(customer.router, prefix="/api/customer", tags=["customer"])
api_router.include_router(conversation.router, prefix="/api/conversation", tags=["conversation"])
api_router.include_router(message.router, prefix="/api/message", tags=["message"])
api_router.include_router(support.router, prefix="/api/support", tags=["support"])
api_router.include_router(third.router, prefix="/api/third", tags=["third"])
api_router.include_router(workflow.router, prefix="/api/workflow", tags=["workflow"])
api_router.include_router(auth.router, prefix="/api/auth", tags=["auth"])
# dashboard_extra 的特殊静态路由要先于通用 /{resource}/{id} 动态段注册，
# 避免具体路径被当成某资源的 id 吞掉。
_dashboard_extra = APIRouter()
_dashboard_extra.include_router(dashboard_extra.router)
api_router.include_router(
    build_dashboard_router(extra_router=_dashboard_extra),
    prefix="/api/dashboard",
    tags=["dashboard"],
)
api_router.include_router(ws.router, prefix="/api/ws", tags=["ws"])
