"""M25: skill runtime (P1-5) — bound skills reach the prompt and the toolset."""

from __future__ import annotations

import json

import pytest

from kf_agent.agent.graph import AgentGraph
from kf_agent.agent.skills import (
    build_skill_instruction,
    load_skills,
    parse_skill_ids,
    skill_tool_whitelist,
)
from kf_agent.models.agent import SkillDefinition


def add_skill(session, *, status=0, name="退款处理", instruction="先核对订单再答复", tools=None, sid=None):
    row = SkillDefinition(
        name=name,
        instruction=instruction,
        examples=json.dumps(["订单 SO-1 未到账"], ensure_ascii=False),
        tool_whitelist=json.dumps(tools or [], ensure_ascii=False),
        status=status,
    )
    if sid is not None:
        row.id = sid
    session.add(row)
    return row


class TestParsing:
    def test_parse_variants(self):
        assert parse_skill_ids("1, 2,2, x, 0, -3") == [1, 2]
        assert parse_skill_ids([3, "4", None]) == [3, 4]
        assert parse_skill_ids(5) == [5]
        assert parse_skill_ids("") == []
        assert parse_skill_ids(None) == []

    def test_whitelist_union(self):
        skills = [
            {"toolWhitelist": ["query_order", "create_ticket"]},
            {"toolWhitelist": ["create_ticket", "handoff_to_human"]},
        ]
        assert skill_tool_whitelist(skills) == [
            "query_order",
            "create_ticket",
            "handoff_to_human",
        ]

    def test_empty_whitelist_means_no_restriction(self):
        assert skill_tool_whitelist([{"instruction": "x"}]) is None
        assert skill_tool_whitelist([]) is None

    def test_instruction_includes_examples(self):
        text = build_skill_instruction(
            [{"name": "退款", "instruction": "先核对订单", "examples": ["例1", "例2", "例3"]}]
        )
        assert "## 退款" in text
        assert "先核对订单" in text
        assert "例1" in text and "例2" in text
        assert "例3" not in text  # capped at two examples

    def test_instruction_skips_empty_and_truncates(self):
        assert build_skill_instruction([{"name": "x", "instruction": "   "}]) == ""
        long = build_skill_instruction([{"instruction": "a" * 5000}])
        assert len(long) == 4000


class TestLoading:
    @pytest.mark.asyncio
    async def test_loads_enabled_skills_only(self, db_session):
        enabled = add_skill(db_session)
        add_skill(db_session, status=1, name="已停用")
        await db_session.flush()

        skills = await load_skills(db_session, str(enabled.id))
        assert [s["name"] for s in skills] == ["退款处理"]

    @pytest.mark.asyncio
    async def test_missing_ids_are_ignored(self, db_session):
        assert await load_skills(db_session, "99999") == []
        assert await load_skills(db_session, "") == []

    @pytest.mark.asyncio
    async def test_bad_json_columns_degrade_to_empty_lists(self, db_session):
        row = SkillDefinition(name="坏数据", instruction="x", examples="not json")
        db_session.add(row)
        await db_session.flush()
        skills = await load_skills(db_session, str(row.id))
        assert [s["name"] for s in skills] == ["坏数据"]
        assert skills[0]["examples"] == []
        assert skills[0]["toolWhitelist"] == []


@pytest.mark.asyncio
async def test_skill_definitions_are_table_backed(create_crud_client):
    """P1-5 acceptance 4: skill rows are real SQL rows, not JSON documents."""
    from sqlalchemy import func, select

    from kf_agent.models.agent import SkillDefinition

    client = create_crud_client
    created = (
        await client.post(
            "/api/dashboard/skill-definition/create",
            json={
                "name": "退款处理",
                "description": "退款流程",
                "instruction": "先核对订单，再给出退款路径",
                "examples": ["礼包未到账", "重复扣款"],
                "toolWhitelist": ["query_order", "create_ticket_confirm"],
                "remark": "验收",
            },
        )
    ).json()
    assert created["success"] is True, created
    skill_id = created["data"]["id"]
    assert created["data"]["examples"] == ["礼包未到账", "重复扣款"]
    assert created["data"]["toolWhitelist"] == ["query_order", "create_ticket_confirm"]

    rows = (await client.get("/api/dashboard/skill-definition/list")).json()["data"]["results"]
    assert [row["id"] for row in rows] == [skill_id]
    assert rows[0]["toolWhitelist"] == ["query_order", "create_ticket_confirm"]

    updated = (
        await client.post(
            "/api/dashboard/skill-definition/update",
            json={"id": skill_id, "toolWhitelist": ["query_order"]},
        )
    ).json()
    assert updated["success"] is True, updated
    assert updated["data"]["toolWhitelist"] == ["query_order"]

    async with client.test_factory() as session:
        total = (await session.execute(select(func.count()).select_from(SkillDefinition))).scalar()
        row = await session.get(SkillDefinition, skill_id)
        assert total == 1
        assert row.instruction.startswith("先核对订单")
        assert "query_order" in row.tool_whitelist


@pytest.mark.asyncio
async def test_update_snapshots_history_and_restore_rolls_back(create_crud_client):
    """The 恢复 button sends only ``id``; the previous edit must come back."""
    client = create_crud_client
    created = (
        await client.post(
            "/api/dashboard/skill-definition/create",
            json={
                "name": "初版",
                "instruction": "初版说明",
                "examples": ["例1"],
                "toolWhitelist": ["query_order"],
            },
        )
    ).json()["data"]
    skill_id = created["id"]

    await client.post(
        "/api/dashboard/skill-definition/update",
        json={
            "id": skill_id,
            "name": "改版",
            "instruction": "改版说明",
            "examples": ["例2"],
            "toolWhitelist": ["query_order", "create_ticket_confirm"],
        },
    )

    restored = (
        await client.post("/api/dashboard/skill-definition/restore", json={"id": skill_id})
    ).json()
    assert restored["success"] is True, restored
    assert restored["data"]["version"] == 1
    assert restored["data"]["name"] == "初版"
    assert restored["data"]["instruction"] == "初版说明"
    assert restored["data"]["toolWhitelist"] == ["query_order"]

    # An explicit version is honoured too, and an unknown one is a 404-style error.
    missing = (
        await client.post(
            "/api/dashboard/skill-definition/restore", json={"id": skill_id, "version": 99}
        )
    ).json()
    assert missing["success"] is False


class TestGraphInjection:
    @pytest.mark.asyncio
    async def test_skill_instruction_lands_in_system_prompt(self):
        graph = AgentGraph(use_context_engine=False, skill_instruction="先核对订单再答复")
        state = graph.initial_state("我的礼包没到账", evidence=[{"id": "KB-1", "text": "24小时"}])
        state = await graph.prepare_turn(state)
        system = state["messages"][0]
        assert system["role"] == "system"
        assert "[Skills]" in system["content"]
        assert "先核对订单再答复" in system["content"]

    @pytest.mark.asyncio
    async def test_no_instruction_means_no_block(self):
        graph = AgentGraph(use_context_engine=False)
        state = graph.initial_state("你好")
        state = await graph.prepare_turn(state)
        assert "[Skills]" not in state["messages"][0]["content"]

    def test_tool_whitelist_restricts_agent_tools(self):
        graph = AgentGraph(tool_names=["query_order", "tool_search"])
        names = graph.effective_tool_names()
        assert set(names) == {"query_order", "tool_search"}

    def test_no_whitelist_exposes_full_catalog(self):
        graph = AgentGraph()
        assert len(graph.effective_tool_names()) > 2


class TestAudit:
    @pytest.mark.asyncio
    async def test_bound_skill_is_recorded_as_agent_step(self, db_session, monkeypatch):
        from sqlalchemy import select

        from kf_agent.models.agent import AgentStep
        from kf_agent.services import stream_agent_reply

        class MockGateway:
            def is_configured(self) -> bool:
                return False

        monkeypatch.setattr("kf_agent.services.gateway", MockGateway())
        skill = add_skill(db_session, instruction="先核对订单", tools=["query_order"])
        await db_session.flush()

        outcome: dict = {}
        async for _event in stream_agent_reply(
            "我的礼包没到账",
            session=db_session,
            skill_ids=str(skill.id),
            outcome=outcome,
        ):
            pass

        steps = (
            await db_session.execute(select(AgentStep).where(AgentStep.step_type == "skill"))
        ).scalars().all()
        assert len(steps) == 1
        assert steps[0].step_code == f"skill:{skill.id}"
        assert "先核对订单" in (steps[0].output_preview or "")
        assert outcome["audit_run_id"]
