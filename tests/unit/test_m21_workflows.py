"""Workflow surface: publish/versions, run persistence and run projections.

Two classes of shell behaviour this locks down:

* ``/ai-workflow/publish`` bumped a counter in the workflow payload only, so
  ``version/list`` and ``restore-version`` had nothing to read and the agent
  binding stored a version *number* where the UI expects a version *id*.
* ``/ai-workflow/run/*`` read a ``workflow-run`` JSON store that nothing ever
  wrote, while the reference implementation persists every execution to
  ``t_ai_workflow_run`` / ``t_ai_workflow_node_run``.
"""

from __future__ import annotations

import json

import pytest

from kf_agent.models.agent import AIAgent
from kf_agent.models.conversation import Conversation
from kf_agent.workflow import execute_bound_workflow

DEFINITION = {
    "schemaVersion": 1,
    "nodes": [
        {"id": "start", "type": "start", "data": {"config": {}}},
        {
            "id": "llm",
            "type": "llm_reply",
            "data": {"config": {"prompt": "answer the visitor"}},
        },
        {"id": "end", "type": "reply", "data": {"config": {}}},
    ],
    "edges": [
        {"sourceNodeID": "start", "targetNodeID": "llm"},
        {"sourceNodeID": "llm", "targetNodeID": "end"},
    ],
}


@pytest.fixture(autouse=True)
def offline_llm(monkeypatch):
    """The DAG's ``llm_reply`` node falls back to a deterministic mock.

    Without this the tests hit whatever provider key the developer has in
    ``.env`` and each run costs a real request.
    """
    from kf_agent.llm import gateway

    monkeypatch.setattr(gateway, "is_configured", lambda: False, raising=False)
    yield


async def _create_workflow(client, name: str = "退订分流") -> dict:
    response = await client.post(
        "/api/dashboard/ai-workflow/create",
        json={"name": name, "description": "d", "definition": DEFINITION},
    )
    return response.json()["data"]


async def _publish(client, workflow_id: int) -> dict:
    response = await client.post(
        "/api/dashboard/ai-workflow/publish",
        json={"workflowId": workflow_id, "definition": DEFINITION},
    )
    return response.json()


# ------------------------------------------------------------------ versions
@pytest.mark.asyncio
async def test_publish_mints_a_version_row_and_stamps_the_workflow(create_crud_client):
    client = create_crud_client
    workflow = await _create_workflow(client)
    assert workflow["draftDefinition"]["nodes"], "draftDefinition must reach the canvas"
    assert workflow["publishedVersionId"] == 0

    published = await _publish(client, workflow["id"])
    assert published["success"] is True, published
    version = published["data"]
    # AIWorkflowVersion: the workbench stores version.id as the bound version.
    assert version["id"] > 0
    assert version["workflowId"] == workflow["id"]
    assert version["version"] == 1
    assert version["definition"]["nodes"] == DEFINITION["nodes"]
    assert version["definitionHash"]
    assert version["publishedAt"]

    detail = (await client.get(f"/api/dashboard/ai-workflow/{workflow['id']}")).json()["data"]
    assert detail["publishedVersionId"] == version["id"]
    assert detail["draftDefinition"]["edges"] == DEFINITION["edges"]


@pytest.mark.asyncio
async def test_version_list_pages_by_workflow_id(create_crud_client):
    client = create_crud_client
    workflow = await _create_workflow(client)
    other = await _create_workflow(client, "另一个")
    await _publish(client, workflow["id"])
    await _publish(client, workflow["id"])
    await _publish(client, other["id"])

    page = (
        await client.get(
            "/api/dashboard/ai-workflow/version/list",
            params={"workflowId": workflow["id"], "limit": 50},
        )
    ).json()["data"]
    assert page["page"]["total"] == 2
    assert [item["version"] for item in page["results"]] == [2, 1]
    assert all(item["workflowId"] == workflow["id"] for item in page["results"])


@pytest.mark.asyncio
async def test_restore_version_copies_the_definition_back_to_the_draft(create_crud_client):
    client = create_crud_client
    workflow = await _create_workflow(client)
    first = (await _publish(client, workflow["id"]))["data"]

    changed = json.loads(json.dumps(DEFINITION))
    changed["nodes"][1]["data"]["config"]["prompt"] = "changed"
    await client.post(
        "/api/dashboard/ai-workflow/update",
        json={"id": workflow["id"], "definition": changed},
    )
    detail = (await client.get(f"/api/dashboard/ai-workflow/{workflow['id']}")).json()["data"]
    assert detail["draftDefinition"]["nodes"][1]["data"]["config"]["prompt"] == "changed"

    restored = await client.post(
        "/api/dashboard/ai-workflow/restore-version",
        json={"workflowId": workflow["id"], "workflowVersionId": first["id"]},
    )
    assert restored.json()["success"] is True
    detail = (await client.get(f"/api/dashboard/ai-workflow/{workflow['id']}")).json()["data"]
    assert detail["draftDefinition"]["nodes"][1]["data"]["config"]["prompt"] == (
        "answer the visitor"
    )


@pytest.mark.asyncio
async def test_usage_resolves_the_published_version_of_a_binding(create_crud_client):
    client = create_crud_client
    workflow = await _create_workflow(client)
    version = (await _publish(client, workflow["id"]))["data"]

    factory = client.test_factory
    async with factory() as session:
        session.add(
            AIAgent(
                name="客服机器人",
                status=0,
                workflow_bindings=json.dumps(
                    [
                        {
                            "workflowId": workflow["id"],
                            "workflowVersionId": version["id"],
                            "enabled": True,
                        }
                    ]
                ),
            )
        )
        await session.commit()

    usage = (await client.get(f"/api/dashboard/ai-workflow/{workflow['id']}/usage")).json()["data"]
    assert len(usage) == 1
    assert usage[0]["aiAgentName"] == "客服机器人"
    assert usage[0]["workflowVersionId"] == version["id"]
    assert usage[0]["workflowVersion"] == 1
    assert usage[0]["enabled"] is True


# ---------------------------------------------------------------------- runs
async def _seed_run(client, *, workflow_id: int, version_id: int, agent_id: int, conv_id: int):
    async with client.test_factory() as session:
        agent = await session.get(AIAgent, agent_id)
        execution = await execute_bound_workflow(
            session,
            agent=agent,
            conversation_id=conv_id,
            message_id=1,
            user_message="我要退款",
        )
        await session.commit()
    return execution


async def _seed_agent_and_conversation(client, *, workflow_id: int, version_id: int):
    async with client.test_factory() as session:
        agent = AIAgent(
            name="售后助手",
            status=0,
            workflow_bindings=json.dumps(
                [
                    {
                        "workflowId": workflow_id,
                        "workflowVersionId": version_id,
                        "enabled": True,
                    }
                ]
            ),
        )
        session.add(agent)
        await session.flush()
        conv = Conversation(customer_name="张三", status=1, service_mode=3, ai_agent_id=agent.id)
        session.add(conv)
        await session.commit()
        return agent.id, conv.id


@pytest.mark.asyncio
async def test_bound_workflow_persists_a_run_and_every_node(create_crud_client):
    client = create_crud_client
    workflow = await _create_workflow(client)
    version = (await _publish(client, workflow["id"]))["data"]
    agent_id, conv_id = await _seed_agent_and_conversation(
        client, workflow_id=workflow["id"], version_id=version["id"]
    )

    execution = await _seed_run(
        client,
        workflow_id=workflow["id"],
        version_id=version["id"],
        agent_id=agent_id,
        conv_id=conv_id,
    )
    assert execution is not None
    assert execution.status == 1
    assert execution.workflow_id == workflow["id"]
    assert execution.workflow_version_id == version["id"]

    detail = (await client.get(f"/api/dashboard/ai-workflow/run/{execution.run_id}")).json()["data"]
    assert detail["workflowName"] == "退订分流"
    assert detail["workflowVersion"] == 1
    assert detail["aiAgentName"] == "售后助手"
    assert detail["statusName"] == "completed"
    assert detail["conversationId"] == conv_id
    assert detail["definition"]["nodes"], "the audit graph needs the executed definition"
    assert [node["nodeId"] for node in detail["nodes"]] == ["start", "llm", "end"]
    assert all(node["statusName"] == "completed" for node in detail["nodes"])
    assert detail["nodes"][1]["outputPreview"], "node output preview feeds the graph"


@pytest.mark.asyncio
async def test_run_list_projects_the_table_columns(create_crud_client):
    client = create_crud_client
    workflow = await _create_workflow(client)
    version = (await _publish(client, workflow["id"]))["data"]
    agent_id, conv_id = await _seed_agent_and_conversation(
        client, workflow_id=workflow["id"], version_id=version["id"]
    )
    await _seed_run(
        client,
        workflow_id=workflow["id"],
        version_id=version["id"],
        agent_id=agent_id,
        conv_id=conv_id,
    )

    page = (
        await client.get(
            "/api/dashboard/ai-workflow/run/list",
            params={"aiAgentId": agent_id, "status": "all", "limit": 20},
        )
    ).json()["data"]
    assert page["page"]["total"] == 1
    run = page["results"][0]
    assert run["workflowName"] == "退订分流"
    assert run["workflowVersion"] == 1
    assert run["aiAgentName"] == "售后助手"
    assert run["statusName"] == "completed"
    assert run["startedAt"] and run["endedAt"]
    assert isinstance(run["durationMs"], int)
    assert run["errorMessage"] == ""


@pytest.mark.asyncio
async def test_invalid_definition_is_recorded_as_a_failed_run(create_crud_client):
    client = create_crud_client
    broken = {
        "nodes": [
            {"id": "start", "type": "start", "data": {}},
            {"id": "ghost", "type": "no_such_node", "data": {}},
        ],
        "edges": [{"sourceNodeID": "start", "targetNodeID": "ghost"}],
    }
    workflow = (
        await client.post(
            "/api/dashboard/ai-workflow/create",
            json={"name": "坏流程", "definition": broken},
        )
    ).json()["data"]
    agent_id, conv_id = await _seed_agent_and_conversation(
        client, workflow_id=workflow["id"], version_id=0
    )

    execution = await _seed_run(
        client,
        workflow_id=workflow["id"],
        version_id=0,
        agent_id=agent_id,
        conv_id=conv_id,
    )
    assert execution is not None
    assert execution.status == 3
    assert execution.error

    detail = (await client.get(f"/api/dashboard/ai-workflow/run/{execution.run_id}")).json()["data"]
    assert detail["statusName"] == "failed"
    assert "handler" in detail["errorMessage"]
    assert detail["nodes"] == []


@pytest.mark.asyncio
async def test_agent_without_a_binding_does_not_create_a_run(create_crud_client):
    client = create_crud_client
    async with client.test_factory() as session:
        agent = AIAgent(name="无流程", status=0)
        session.add(agent)
        await session.commit()
        agent_id = agent.id

    async with client.test_factory() as session:
        agent = await session.get(AIAgent, agent_id)
        assert await execute_bound_workflow(session, agent=agent, user_message="hi") is None

    page = (await client.get("/api/dashboard/ai-workflow/run/list")).json()["data"]
    assert page["page"]["total"] == 0
