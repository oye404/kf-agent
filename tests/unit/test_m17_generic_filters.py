"""The generic CRUD engine must actually filter, not just paginate.

Every dashboard page pipes its form state straight into the query string
(``?aiAgentId=3&status=1&code=ACME``). If the engine ignores those parameters
the UI shows the full table no matter what the user typed, which reads as
"broken" even though the endpoint answers 200. These tests pin the mapping
down for both repository kinds:

* table-backed resources (``ai-config``, ``company``)
* JSON-store resources (``quick-reply``, ``skill-definition``)
"""

from __future__ import annotations

import pytest


async def _get(client, path: str, **query) -> dict:
    params = {k: v for k, v in query.items() if v is not None}
    response = await client.get(path, params=params)
    return response.json()


async def _page(client, path: str, **query) -> dict:
    return (await _get(client, path, **query))["data"]


async def _rows(client, path: str, **query) -> list[dict]:
    return (await _page(client, path, **query))["results"]


@pytest.mark.asyncio
async def test_store_resource_filters_on_payload_fields(create_crud_client):
    client = create_crud_client
    for title, group in (("退款话术", "售后"), ("物流话术", "售后"), ("开户指引", "售前")):
        await client.post(
            "/api/dashboard/quick-reply/create",
            json={
                "groupName": group,
                "title": title,
                "content": f"{title}正文",
                "status": 0,
                "sortNo": 0,
            },
        )

    by_title = await _page(client, "/api/dashboard/quick-reply/list", title="退款")
    assert [r["title"] for r in by_title["results"]] == ["退款话术"]
    assert by_title["page"]["total"] == 1

    by_group = await _page(client, "/api/dashboard/quick-reply/list", groupName="售前")
    assert [r["title"] for r in by_group["results"]] == ["开户指引"]

    # Group and title must AND together, not OR.
    combined = await _page(
        client, "/api/dashboard/quick-reply/list", groupName="售前", title="退款"
    )
    assert combined["results"] == []


@pytest.mark.asyncio
async def test_store_resource_filters_on_status_and_sorts(create_crud_client):
    client = create_crud_client
    for title, status, sort_no in (("乙", 0, 20), ("甲", 0, 10), ("丙", 1, 5)):
        await client.post(
            "/api/dashboard/quick-reply/create",
            json={
                "groupName": "g",
                "title": title,
                "content": "c",
                "status": status,
                "sortNo": sort_no,
            },
        )

    enabled = await _rows(client, "/api/dashboard/quick-reply/list", status=0)
    assert [r["title"] for r in enabled] == ["甲", "乙"]

    disabled = await _rows(client, "/api/dashboard/quick-reply/list", status=1)
    assert [r["title"] for r in disabled] == ["丙"]

    # "all" is the page's sentinel for "no status filter".
    everything = await _page(client, "/api/dashboard/quick-reply/list", status="all")
    assert everything["page"]["total"] == 3


@pytest.mark.asyncio
async def test_pagination_controls_are_never_treated_as_filters(create_crud_client):
    client = create_crud_client
    for title in ("t1", "t2"):
        await client.post(
            "/api/dashboard/quick-reply/create",
            json={"groupName": "g", "title": title, "content": "c", "status": 0, "sortNo": 0},
        )
    payload = await _page(
        client, "/api/dashboard/quick-reply/list", page=1, limit=20, sort="id", order="desc"
    )
    # page/limit/sort/order are controls: total must stay 2, limit must apply.
    assert payload["page"]["total"] == 2
    assert payload["page"]["limit"] == 20
    assert len(payload["results"]) == 2


@pytest.mark.asyncio
async def test_table_resource_filters_on_arbitrary_columns(create_crud_client):
    client = create_crud_client
    for name, model_type, provider in (
        ("gpt-4o", "llm", "openai"),
        ("text-embedding-3", "embedding", "openai"),
        ("bge-rerank", "rerank", "baai"),
    ):
        created = await client.post(
            "/api/dashboard/ai-config/create",
            json={
                "name": name,
                "provider": provider,
                "modelType": model_type,
                "modelName": name,
                "baseUrl": "",
                "apiKey": "",
                "status": 0,
            },
        )
        assert created.json()["success"] is True, created.json()

    llm = await _rows(client, "/api/dashboard/ai-config/list", modelType="llm")
    assert [r["name"] for r in llm] == ["gpt-4o"]

    openai = await _rows(client, "/api/dashboard/ai-config/list", provider="openai")
    assert {r["name"] for r in openai} == {"gpt-4o", "text-embedding-3"}

    by_name = await _rows(client, "/api/dashboard/ai-config/list", name="embedding")
    assert [r["name"] for r in by_name] == ["text-embedding-3"]


@pytest.mark.asyncio
async def test_table_resource_filters_on_code_substring(create_crud_client):
    client = create_crud_client
    for code in ("ACME", "GLOBEX"):
        await client.post("/api/dashboard/company/create", json={"code": code, "name": code})

    exact = await _rows(client, "/api/dashboard/company/list", code="ACME")
    assert [r["code"] for r in exact] == ["ACME"]

    # ``code`` is a free-text field, so the page's search box does contains-match.
    partial = await _rows(client, "/api/dashboard/company/list", code="GLOB")
    assert [r["code"] for r in partial] == ["GLOBEX"]


@pytest.mark.asyncio
async def test_keyword_searches_every_text_column(create_crud_client):
    client = create_crud_client
    await client.post("/api/dashboard/company/create", json={"code": "ACME", "name": "Acme Corp"})
    await client.post("/api/dashboard/company/create", json={"code": "ZZZ", "name": "Nonexistent"})

    found = await _rows(client, "/api/dashboard/company/list", keyword="Acme")
    assert [r["code"] for r in found] == ["ACME"]


@pytest.mark.asyncio
async def test_creator_name_is_resolved_and_stamped_from_session(create_crud_client):
    client = create_crud_client
    user = (
        await client.post(
            "/api/dashboard/user/create",
            json={
                "username": "carol",
                "nickname": "Carol",
                "password": "Secret123!",
                "userType": "employee",
            },
        )
    ).json()["data"]
    user_id = user.get("id") or user.get("userId")

    created = (
        await client.post(
            "/api/dashboard/quick-reply/create",
            json={
                "groupName": "g",
                "title": "带创建人",
                "content": "c",
                "status": 0,
                "sortNo": 0,
                "createUserId": user_id,
            },
        )
    ).json()["data"]
    assert created["createUserName"] == "Carol"
    assert created["createdBy"] == user_id

    rows = await _rows(client, "/api/dashboard/quick-reply/list", title="带创建人")
    assert rows[0]["createUserName"] == "Carol"


@pytest.mark.asyncio
async def test_table_resource_resolves_creator_name(create_crud_client):
    client = create_crud_client
    user = (
        await client.post(
            "/api/dashboard/user/create",
            json={
                "username": "dave",
                "nickname": "Dave",
                "password": "Secret123!",
                "userType": "employee",
            },
        )
    ).json()["data"]
    user_id = user.get("id") or user.get("userId")

    created = (
        await client.post(
            "/api/dashboard/company/create",
            json={"code": "INITECH", "name": "Initech", "createUserId": user_id},
        )
    ).json()["data"]
    assert created["createUserName"] == "Dave"

    rows = await _rows(client, "/api/dashboard/company/list", code="INITECH")
    assert rows[0]["createUserName"] == "Dave"


@pytest.mark.asyncio
async def test_store_list_all_honours_filters(create_crud_client):
    client = create_crud_client
    await client.post(
        "/api/dashboard/skill-definition/create",
        json={
            "name": "退货判定",
            "description": "desc",
            "instruction": "i",
            "examples": ["a"],
            "toolWhitelist": ["order.query"],
            "remark": "",
        },
    )
    await client.post(
        "/api/dashboard/skill-definition/create",
        json={
            "name": "发票开具",
            "description": "desc",
            "instruction": "i",
            "examples": [],
            "toolWhitelist": [],
            "remark": "",
        },
    )

    everything = (await _get(client, "/api/dashboard/skill-definition/list_all"))["data"]
    assert len(everything) == 2

    filtered = (await _get(client, "/api/dashboard/skill-definition/list_all", name="退货"))["data"]
    assert [r["name"] for r in filtered] == ["退货判定"]
