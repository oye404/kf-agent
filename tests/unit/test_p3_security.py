"""Security hardening tests: visitor auth, rate limit, uploads, headers, CORS.

这些是 2026-11 上线加固的直接回归防线：访客端点收口、HTTP 限流、上传白名单、
安全响应头、CORS 白名单。任何一项回归都意味着公网部署重新出现已知漏洞。
"""

from __future__ import annotations

import pytest


async def _conversation(client, customer_id: int = 7777, **kwargs) -> int:
    async with client.test_factory() as session:
        from kf_agent.models.conversation import Conversation

        conv = Conversation(
            customer_id=customer_id, customer_name="安全测试", status=1,
            service_mode=3, **kwargs,
        )
        session.add(conv)
        await session.commit()
        return conv.id


@pytest.fixture(autouse=True)
def _rate_limit_off(monkeypatch):
    """限流默认关闭——只有限流专项测试打开它，避免用例间计数串扰。"""
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "rate_limit_enabled", False, raising=False)


@pytest.mark.asyncio
async def test_visitor_endpoints_reject_missing_and_foreign_tokens(create_crud_client, customer_token_factory):
    """无令牌 100401；他人令牌拿到的是 NOT_FOUND 而不是会话内容。"""
    client = create_crud_client
    conversation_id = await _conversation(client, customer_id=7777)

    # 无令牌：统一 100401（不是员工侧的 3000，避免前端误清员工会话）
    response = await client.get(f"/api/message/list?conversationId={conversation_id}")
    body = response.json()
    assert body["success"] is False and body["errorCode"] == 100401, body

    # 员工令牌冒充访客令牌：两条信任域隔离，type 不对就拒绝
    from kf_agent.auth import create_access_token

    client.headers["Authorization"] = f"Bearer {create_access_token({'sub': '1', 'sid': 'x'})}"
    body = (await client.get(f"/api/message/list?conversationId={conversation_id}")).json()
    assert body["errorCode"] == 100401, body
    client.headers.pop("Authorization")

    # 他人令牌：NOT_FOUND，不区分"不存在"与"不是你的"
    client.headers["Authorization"] = f"Bearer {customer_token_factory(9999)}"
    body = (await client.get(f"/api/message/list?conversationId={conversation_id}")).json()
    assert body["success"] is False and body["errorCode"] == 100404, body
    client.headers.pop("Authorization")


@pytest.mark.asyncio
async def test_message_send_rejects_overlong_content(create_crud_client, visitor_auth_headers):
    """消息正文上限（防无限烧 LLM token），校验失败走 100001 而非 422。"""
    client = create_crud_client
    conversation_id = await _conversation(client)
    response = await client.post(
        "/api/message/send",
        headers=visitor_auth_headers,
        json={"conversationId": conversation_id, "content": "啊" * 9000},
    )
    body = response.json()
    assert response.status_code == 200 and body["success"] is False, body
    assert body["errorCode"] == 100001, body


@pytest.mark.asyncio
async def test_upload_rejects_disallowed_extensions(create_crud_client, visitor_auth_headers):
    """上传白名单：脚本/可执行文件必须被拒。"""
    client = create_crud_client
    conversation_id = await _conversation(client)
    response = await client.post(
        "/api/message/upload_attachment",
        headers=visitor_auth_headers,
        data={"conversationId": str(conversation_id)},
        files={"file": ("evil.sh", b"#!/bin/sh\nrm -rf /", "application/x-sh")},
    )
    body = response.json()
    assert body["success"] is False and "not allowed" in (body.get("message") or ""), body


@pytest.mark.asyncio
async def test_rate_limit_blocks_flooded_session_exchange(create_crud_client, monkeypatch):
    """session_exchange 超过每分钟上限后返回 100429。"""
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "rate_limit_enabled", True, raising=False)
    monkeypatch.setattr(settings, "rate_limit_session_exchange_per_minute", 3, raising=False)
    headers = {"X-Channel-Id": "web", "X-External-Id": "rl-test"}
    codes = []
    for _ in range(5):
        response = await create_crud_client.post(
            "/api/customer/session_exchange", headers=headers
        )
        codes.append(response.json().get("errorCode"))
    assert codes[-1] == 100429, codes
    assert 0 in codes[:3], codes  # 前几次在限额内


@pytest.mark.asyncio
async def test_security_headers_present_on_every_response(create_crud_client):
    client = await create_crud_client.get("/api/health")
    assert client.headers.get("x-content-type-options") == "nosniff"
    assert client.headers.get("referrer-policy") == "no-referrer"
    assert "frame-ancestors" in (client.headers.get("content-security-policy") or "")


@pytest.mark.asyncio
async def test_cors_allowlist_blocks_unknown_origin(create_crud_client, monkeypatch):
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "cors_allowed_origins", "https://good.example.com", raising=False)
    denied = await create_crud_client.get(
        "/api/health", headers={"Origin": "https://evil.example.com"}
    )
    assert "access-control-allow-origin" not in denied.headers
    allowed = await create_crud_client.get(
        "/api/health", headers={"Origin": "https://good.example.com"}
    )
    assert allowed.headers.get("access-control-allow-origin") == "https://good.example.com"
