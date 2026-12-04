"""M16: AI agent editor, channel and customer projections.

These were the pages that looked "implemented" (routes existed, lists returned
200) but could not actually be used:

* ``POST /ai-agent/create`` failed with ``expected str, got list`` because the
  editor posts arrays onto text columns;
* channel/customer ``remark`` was accepted and dropped (no column);
* customer ``gender`` came back as a string while the UI compares integers.
"""

from __future__ import annotations

import pytest


async def _ai_config(client) -> dict:
    response = await client.post(
        "/api/dashboard/ai-config/create",
        json={"name": "默认通义", "modelType": "llm", "modelName": "qwen3.5-plus"},
    )
    assert response.json()["success"] is True, response.text
    return response.json()["data"]


@pytest.mark.asyncio
async def test_ai_agent_create_accepts_list_fields(create_crud_client):
    """The editor payload carries arrays; storing them used to raise a 500."""
    client = create_crud_client
    config = await _ai_config(client)

    response = await client.post(
        "/api/dashboard/ai-agent/create",
        json={
            "name": "客服助手",
            "description": "处理售后",
            "aiConfigId": config["id"],
            "serviceMode": 3,
            "systemPrompt": "你是客服",
            "welcomeMessage": "您好",
            "replyTimeoutSeconds": 180,
            "rolloutPercent": 100,
            "teamIds": [1, 2],
            "knowledgeBaseIds": [3],
            "skillIds": [4],
            "mcpTools": [
                {
                    "toolCode": "query_order",
                    "serverCode": "builtin",
                    "toolName": "query_order",
                    "title": "查订单",
                    "description": "",
                    "riskLevel": "read",
                    "requireConfirmation": False,
                }
            ],
            "workflowBindings": [{"workflowId": 9, "nodeId": "start"}],
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["name"] == "客服助手"
    assert data["aiConfigName"] == "默认通义"
    assert data["statusName"] == "启用"
    assert data["serviceModeName"] == "AI 接待"
    assert data["teamIds"] == [1, 2]
    assert [t["id"] for t in data["teams"]] == [1, 2]
    assert data["knowledgeBaseIds"] == [3]
    assert data["skillIds"] == [4]
    assert data["mcpTools"][0]["toolCode"] == "query_order"
    assert data["workflowBindings"][0]["workflowId"] == 9


@pytest.mark.asyncio
async def test_ai_agent_update_and_detail_round_trip(create_crud_client):
    client = create_crud_client
    created = (
        await client.post(
            "/api/dashboard/ai-agent/create",
            json={"name": "质检助手", "serviceMode": 1, "teamIds": [1], "skillIds": []},
        )
    ).json()["data"]

    updated = await client.post(
        "/api/dashboard/ai-agent/update",
        json={
            "id": created["id"],
            "teamIds": [5, 6],
            "skillIds": [7],
            "handoffMode": 2,
            "fallbackMode": 1,
        },
    )
    data = updated.json()["data"]
    assert data["teamIds"] == [5, 6]
    assert data["skillIds"] == [7]
    assert data["handoffMode"] == 2
    assert data["handoffModeName"] == "按意图转人工"
    assert data["fallbackModeName"] == "转人工"

    detail = (await client.get(f"/api/dashboard/ai-agent/{created['id']}")).json()["data"]
    assert detail["teamIds"] == [5, 6]

    listing = (await client.get("/api/dashboard/ai-agent/list")).json()["data"]["results"]
    row = next(item for item in listing if item["id"] == created["id"])
    assert row["skillIds"] == [7]


@pytest.mark.asyncio
async def test_ai_agent_create_requires_name(create_crud_client):
    response = await create_crud_client.post("/api/dashboard/ai-agent/create", json={"name": " "})
    body = response.json()
    assert body["success"] is False
    assert body["message"] == "name required"


@pytest.mark.asyncio
async def test_channel_keeps_remark_and_exposes_agent_name(create_crud_client):
    client = create_crud_client
    agent = (
        await client.post("/api/dashboard/ai-agent/create", json={"name": "主智能体"})
    ).json()["data"]

    created = await client.post(
        "/api/dashboard/channel/create",
        json={
            "name": "官网挂件",
            "channelType": "web",
            "channelId": "web-1",
            "aiAgentId": agent["id"],
            "remark": "官网右下角入口",
        },
    )
    assert created.json()["success"] is True, created.text

    listing = (await client.get("/api/dashboard/channel/list")).json()["data"]["results"]
    row = next(item for item in listing if item["channelId"] == "web-1")
    assert row["remark"] == "官网右下角入口"
    assert row["aiAgentName"] == "主智能体"

    detail = (await client.get(f"/api/dashboard/channel/{row['id']}")).json()["data"]
    assert detail["remark"] == "官网右下角入口"


@pytest.mark.asyncio
async def test_customer_profile_fields_persist(create_crud_client):
    client = create_crud_client
    company = (
        await client.post("/api/dashboard/company/create", json={"name": "测试公司", "code": "T1"})
    ).json()["data"]

    created = await client.post(
        "/api/dashboard/customer/create",
        json={
            "name": "张三",
            "gender": 1,
            "companyId": company["id"],
            "primaryMobile": "13800001111",
            "primaryEmail": "z@example.com",
            "remark": "VIP 客户",
        },
    )
    assert created.json()["success"] is True, created.text
    customer_id = created.json()["data"]["id"]

    listing = (await client.get("/api/dashboard/customer/list")).json()["data"]["results"]
    row = next(item for item in listing if item["id"] == customer_id)
    assert row["gender"] == 1
    assert row["remark"] == "VIP 客户"
    # The list feeds an edit form — masked values would be written back.
    assert row["primaryMobile"] == "13800001111"
    assert row["company"]["name"] == "测试公司"

    detail = (await client.get(f"/api/dashboard/customer/{customer_id}")).json()["data"]
    assert detail["remark"] == "VIP 客户"
    assert detail["company"]["code"] == "T1"


@pytest.mark.asyncio
async def test_customer_list_filters(create_crud_client):
    client = create_crud_client
    await client.post(
        "/api/dashboard/customer/create",
        json={"name": "李四", "primaryMobile": "13900002222", "companyId": 0},
    )
    await client.post("/api/dashboard/customer/create", json={"name": "王五"})

    by_keyword = (
        await client.get("/api/dashboard/customer/list", params={"keyword": "13900002222"})
    ).json()["data"]["results"]
    assert [c["name"] for c in by_keyword] == ["李四"]
