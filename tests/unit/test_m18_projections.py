"""Projections on the table-backed and store-backed dashboard resources.

These are the "the endpoint answers 200 but the page renders blanks" cases:
``hasApiKey`` was never computed (and the raw secret *was* returned), the
company list had no ``customerCount``, the run table read ``durationMs`` while
the column is ``latency_ms``, and the run detail dropped the steps and tool
calls that ``t_agent_step`` / ``t_agent_tool_call`` actually hold.
"""

from __future__ import annotations

import pytest


async def _get(client, path: str, **query) -> dict:
    params = {k: v for k, v in query.items() if v is not None}
    response = await client.get(path, params=params)
    return response.json()


async def _post(client, path: str, body: dict) -> dict:
    return (await client.post(path, json=body)).json()


@pytest.mark.asyncio
async def test_ai_config_reports_has_api_key_and_hides_secret(create_crud_client):
    client = create_crud_client
    created = await _post(
        client,
        "/api/dashboard/ai-config/create",
        {
            "name": "primary",
            "provider": "openai",
            "baseUrl": "https://api.openai.com/v1",
            "apiKey": "sk-secret-value",
            "modelType": "llm",
            "modelName": "gpt-4o",
            "status": 0,
            "remark": "主模型",
        },
    )
    assert created["success"] is True, created
    data = created["data"]
    assert data["hasApiKey"] is True
    assert "apiKey" not in data, "the raw secret must never leave the server"
    assert data["remark"] == "主模型"

    row = (await _get(client, "/api/dashboard/ai-config/list"))["data"]["results"][0]
    assert row["hasApiKey"] is True
    assert "apiKey" not in row


@pytest.mark.asyncio
async def test_ai_config_blank_api_key_does_not_wipe_the_stored_secret(create_crud_client):
    client = create_crud_client
    created = await _post(
        client,
        "/api/dashboard/ai-config/create",
        {
            "name": "primary",
            "provider": "openai",
            "baseUrl": "",
            "apiKey": "sk-keep-me",
            "modelType": "llm",
            "modelName": "gpt-4o",
            "status": 0,
            "remark": "",
        },
    )
    config_id = created["data"]["id"]

    # The edit form always opens with an empty apiKey; saving must not clear it.
    updated = await _post(
        client,
        "/api/dashboard/ai-config/update",
        {
            "id": config_id,
            "name": "primary-renamed",
            "provider": "openai",
            "baseUrl": "",
            "apiKey": "",
            "modelType": "llm",
            "modelName": "gpt-4o",
            "status": 0,
            "remark": "",
        },
    )
    assert updated["data"]["hasApiKey"] is True
    assert updated["data"]["name"] == "primary-renamed"

    # A non-empty key still replaces the old one.
    rotated = await _post(
        client, "/api/dashboard/ai-config/update", {"id": config_id, "apiKey": "sk-new"}
    )
    assert rotated["data"]["hasApiKey"] is True


@pytest.mark.asyncio
async def test_company_list_reports_customer_count(create_crud_client):
    client = create_crud_client
    company = (
        await _post(client, "/api/dashboard/company/create", {"code": "ACME", "name": "Acme"})
    )["data"]
    for index in range(2):
        await _post(
            client,
            "/api/dashboard/customer/create",
            {"name": f"客户{index}", "companyId": company["id"], "phone": f"1380000000{index}"},
        )
    await _post(client, "/api/dashboard/company/create", {"code": "EMPTY", "name": "Empty"})

    rows = (await _get(client, "/api/dashboard/company/list"))["data"]["results"]
    by_code = {row["code"]: row for row in rows}
    assert by_code["ACME"]["customerCount"] == 2
    assert by_code["EMPTY"]["customerCount"] == 0


@pytest.mark.asyncio
async def test_workflow_usage_lists_agents_as_an_array(create_crud_client):
    client = create_crud_client
    agent = (
        await _post(client, "/api/dashboard/ai-agent/create", {"name": "客服助手"})
    )["data"]
    workflow = (
        await _post(
            client,
            "/api/dashboard/ai-workflow/create",
            {"name": "退款流程", "description": "", "definition": {}},
        )
    )["data"]

    # Publish creates the version row; usage resolves the version number from it.
    published = await _post(
        client,
        "/api/dashboard/ai-workflow/publish",
        {"id": workflow["id"], "definition": {"nodes": [], "edges": []}},
    )
    version_id = (published.get("data") or {}).get("publishedVersionId") or (
        published.get("data") or {}
    ).get("id")

    await _post(
        client,
        "/api/dashboard/ai-agent/update",
        {
            "id": agent["id"],
            "workflowBindings": [
                {
                    "workflowId": workflow["id"],
                    "workflowVersionId": version_id,
                    "toolName": "refund_flow",
                    "triggerInstruction": "用户要退款时",
                    "priority": 1,
                    "enabled": True,
                }
            ],
        },
    )

    payload = await _get(client, f"/api/dashboard/ai-workflow/{workflow['id']}/usage")
    assert payload["success"] is True
    usage = payload["data"]
    assert isinstance(usage, list), "the dialog maps over this value"
    assert usage and usage[0]["aiAgentId"] == agent["id"]
    assert usage[0]["aiAgentName"] == "客服助手"
    assert usage[0]["enabled"] is True


@pytest.mark.asyncio
async def test_tag_list_all_returns_a_nested_tree(create_crud_client):
    client = create_crud_client
    root = (await _post(client, "/api/dashboard/tag/create", {"name": "售后", "parentId": 0}))[
        "data"
    ]
    child = (
        await _post(
            client,
            "/api/dashboard/tag/create",
            {"name": "退款", "parentId": root["id"]},
        )
    )["data"]
    await _post(
        client,
        "/api/dashboard/tag/create",
        {"name": "换货", "parentId": child["id"]},
    )

    payload = await _get(client, "/api/dashboard/tag/list_all")
    assert payload["success"] is True
    tree = payload["data"]
    assert len(tree) == 1, "children must not leak to the root level"
    assert tree[0]["name"] == "售后"
    assert tree[0]["children"][0]["name"] == "退款"
    assert tree[0]["children"][0]["children"][0]["name"] == "换货"


@pytest.mark.asyncio
async def test_knowledge_directory_list_all_returns_a_tree_per_base(create_crud_client):
    client = create_crud_client
    kb = (
        await _post(
            client,
            "/api/dashboard/knowledge-base/create",
            {"name": "售后知识库", "status": 0},
        )
    )["data"]
    other = (
        await _post(
            client,
            "/api/dashboard/knowledge-base/create",
            {"name": "售前知识库", "status": 0},
        )
    )["data"]
    parent = (
        await _post(
            client,
            "/api/dashboard/knowledge-directory/create",
            {"knowledgeBaseId": kb["id"], "name": "手册", "parentId": 0},
        )
    )["data"]
    await _post(
        client,
        "/api/dashboard/knowledge-directory/create",
        {"knowledgeBaseId": kb["id"], "name": "第一章", "parentId": parent["id"]},
    )
    await _post(
        client,
        "/api/dashboard/knowledge-directory/create",
        {"knowledgeBaseId": other["id"], "name": "别家目录", "parentId": 0},
    )

    tree = (await _get(client, "/api/dashboard/knowledge-directory/list_all", knowledgeBaseId=kb["id"]))[
        "data"
    ]
    assert [node["name"] for node in tree] == ["手册"]
    assert [node["name"] for node in tree[0]["children"]] == ["第一章"]


@pytest.mark.asyncio
async def test_customer_contacts_live_in_their_own_table(create_crud_client):
    """``customer-contact`` was mapped onto the customer table.

    Creating a contact therefore produced an empty customer row, and the list
    answered every customer as if it were a contact method.
    """
    client = create_crud_client
    customer = (
        await _post(client, "/api/dashboard/customer/create", {"name": "赵六", "phone": "13800000000"})
    )["data"]

    created = await _post(
        client,
        "/api/dashboard/customer-contact/create",
        {
            "customerId": customer["id"],
            "contactType": "mobile",
            "contactValue": "13900000000",
            "isPrimary": True,
            "isVerified": False,
            "source": "dashboard",
            "status": 0,
            "remark": "备用号",
        },
    )
    assert created["success"] is True, created
    assert created["data"]["contactValue"] == "13900000000"

    contacts = (await _get(client, "/api/dashboard/customer-contact/list", customerId=customer["id"]))[
        "data"
    ]
    assert isinstance(contacts, list), "the form expects a plain array"
    assert [row["contactValue"] for row in contacts] == ["13900000000"]

    # The customer table must not have grown a second row.
    customers = (await _get(client, "/api/dashboard/customer/list"))["data"]
    assert customers["page"]["total"] == 1


@pytest.mark.asyncio
async def test_save_profile_persists_remark_and_contacts(create_crud_client):
    client = create_crud_client
    customer = (
        await _post(client, "/api/dashboard/customer/create", {"name": "孙七"})
    )["data"]

    saved = await _post(
        client,
        "/api/dashboard/customer/save_profile",
        {
            "id": customer["id"],
            "name": "孙七",
            "gender": 2,
            "companyId": 0,
            "remark": "VIP 客户",
            "contacts": [
                {
                    "contactType": "mobile",
                    "contactValue": "13700000000",
                    "remark": "主号",
                    "isPrimary": True,
                },
                {
                    "contactType": "email",
                    "contactValue": "sun@example.com",
                    "remark": "",
                    "isPrimary": False,
                },
            ],
        },
    )
    assert saved["success"] is True, saved
    assert saved["data"]["contacts"] == 2

    detail = (await _get(client, f"/api/dashboard/customer/{customer['id']}"))["data"]
    assert detail["remark"] == "VIP 客户"
    assert detail["gender"] == 2

    contacts = (await _get(client, "/api/dashboard/customer-contact/list", customerId=customer["id"]))[
        "data"
    ]
    assert {row["contactType"] for row in contacts} == {"mobile", "email"}
    assert contacts[0]["isPrimary"] is True

    # Re-saving with one row removed must delete the dropped contact.
    await _post(
        client,
        "/api/dashboard/customer/save_profile",
        {
            "id": customer["id"],
            "name": "孙七",
            "contacts": [
                {
                    "id": contacts[0]["id"],
                    "contactType": "mobile",
                    "contactValue": "13700000000",
                    "remark": "主号",
                    "isPrimary": True,
                }
            ],
        },
    )
    remaining = (await _get(client, "/api/dashboard/customer-contact/list", customerId=customer["id"]))[
        "data"
    ]
    assert [row["contactType"] for row in remaining] == ["mobile"]


@pytest.mark.asyncio
async def test_mcp_servers_expose_code_endpoint_and_enabled(create_crud_client):
    client = create_crud_client
    await _post(
        client,
        "/api/dashboard/mcp/create",
        {
            "code": "github",
            "name": "GitHub",
            "endpoint": "https://mcp.example.com/sse",
            "timeoutMs": 15000,
            "transport": "sse",
            "status": 0,
        },
    )
    await _post(
        client,
        "/api/dashboard/mcp/create",
        {"code": "legacy", "name": "Legacy", "endpoint": "", "status": 1},
    )

    servers = (await _get(client, "/api/dashboard/mcp/list_servers"))["data"]
    by_code = {server["code"]: server for server in servers}
    assert by_code["github"]["enabled"] is True
    assert by_code["github"]["endpoint"] == "https://mcp.example.com/sse"
    assert by_code["github"]["timeoutMs"] == 15000
    assert by_code["legacy"]["enabled"] is False


@pytest.mark.asyncio
async def test_mcp_list_tools_resolves_the_server_code(create_crud_client):
    """``listMCPTools`` sends ``serverCode``; matching only on ``serverId``
    silently answered the built-in registry instead of the server's tools."""
    client = create_crud_client
    await _post(
        client,
        "/api/dashboard/mcp/create",
        {"code": "github", "name": "GitHub", "transport": "stdio"},
    )

    payload = await _post(client, "/api/dashboard/mcp/list_tools", {"serverCode": "github"})
    # Found the row (handshake attempted) — not "server not found".
    assert payload["success"] is False
    assert "MCP handshake failed" in payload["message"]

    unknown = await _post(client, "/api/dashboard/mcp/list_tools", {"serverCode": "nope"})
    assert unknown["success"] is False
    assert "not found" in unknown["message"].lower()


@pytest.mark.asyncio
async def test_agent_profiles_are_human_seats_not_ai_agents(create_crud_client):
    """``/api/dashboard/agent/*`` serves ``AdminAgentProfile``.

    It used to be mapped onto ``t_ai_agent``: the assignee picker listed AI
    agents as colleagues and creating a seat wrote an AI agent row.
    """
    client = create_crud_client
    user = (
        await _post(
            client,
            "/api/dashboard/user/create",
            {
                "username": "emma",
                "nickname": "Emma",
                "password": "Secret123!",
                "userType": "employee",
            },
        )
    )["data"]
    user_id = user.get("id") or user.get("userId")
    team = (
        await _post(client, "/api/dashboard/agent-team/create", {"name": "售后二组"})
    )["data"]

    created = await _post(
        client,
        "/api/dashboard/agent/create",
        {
            "userId": user_id,
            "teamId": team["id"],
            "agentCode": "A1001",
            "displayName": "",
            "avatar": "",
            "serviceStatus": 1,
            "maxConcurrentCount": 8,
            "priorityLevel": 2,
            "autoAssignEnabled": True,
            "receiveOfflineMessage": False,
            "remark": "夜班",
        },
    )
    assert created["success"] is True, created
    profile = created["data"]
    assert profile["agentCode"] == "A1001"
    assert profile["maxConcurrentCount"] == 8
    # Display name falls back to the account nickname.
    assert profile["displayName"] == "Emma"
    assert profile["username"] == "emma"
    assert profile["teamName"] == "售后二组"

    rows = (await _get(client, "/api/dashboard/agent/list"))["data"]["results"]
    assert [row["agentCode"] for row in rows] == ["A1001"]

    # Creating a seat must not create an AI agent.
    ai_agents = (await _get(client, "/api/dashboard/ai-agent/list"))["data"]
    assert ai_agents["page"]["total"] == 0
