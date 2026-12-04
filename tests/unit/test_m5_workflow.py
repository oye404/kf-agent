"""M5 unit tests: registry single-source-of-truth, DAG executor, condition branches."""

from __future__ import annotations

import pytest

from kf_agent.workflow import (
    WorkflowDef,
    WorkflowExecutor,
    create_default_executor,
    get_spec,
    to_flowgram_node_specs,
    validate_node_type,
)


class TestRegistry:
    def test_all_expected_nodes_registered(self):
        for t in ("start", "intent_recognition", "knowledge_retrieve", "condition",
                  "llm_reply", "query_order", "create_ticket", "handoff", "reply"):
            assert get_spec(t) is not None

    def test_code_node_not_executable(self):
        spec = get_spec("code")
        assert spec is not None
        assert spec.executable is False
        with pytest.raises(ValueError, match="not executable"):
            validate_node_type("code")

    def test_unknown_node_rejected(self):
        with pytest.raises(ValueError, match="Unknown node type"):
            validate_node_type("loop")  # editor bug: offered but backend rejected

    def test_flowgram_specs_match_registry(self):
        specs = to_flowgram_node_specs()
        types = {s["type"] for s in specs}
        assert "start" in types
        assert "code" in types
        # code is disabled in editor (no drift)
        code_spec = next(s for s in specs if s["type"] == "code")
        assert code_spec["disabled"] is True
        # all specs have configSchema
        assert all("configSchema" in s for s in specs)


class TestDAGExecutor:
    @pytest.fixture(autouse=True)
    def _no_real_llm(self, monkeypatch):
        """Keep workflow tests deterministic — no real LLM calls."""
        from kf_agent.config import settings as s
        s.__class__.model_config  # ensure settings loaded
        monkeypatch.setattr(s, "openai_api_key", None)
        monkeypatch.setattr(s, "openai_api_base", None)

    @pytest.mark.asyncio
    async def test_linear_workflow(self):
        wf = WorkflowDef(
            id="wf1",
            nodes=[
                {"id": "n1", "type": "start", "config": {}},
                {"id": "n2", "type": "llm_reply", "config": {}},
                {"id": "n3", "type": "reply", "config": {}},
            ],
            edges=[
                {"source": "n1", "target": "n2"},
                {"source": "n2", "target": "n3"},
            ],
        )
        ex = create_default_executor()
        result = await ex.run(wf, {"user_message": "礼包没到账"})
        assert result.status == "completed"
        assert result.visited == ["n1", "n2", "n3"]
        assert "礼包没到账" in result.outputs["final_reply"]

    @pytest.mark.asyncio
    async def test_condition_true_branch(self):
        wf = WorkflowDef(
            id="wf2",
            nodes=[
                {"id": "n1", "type": "start", "config": {}},
                {"id": "n2", "type": "condition", "config": {
                    "field": "intent", "operator": "eq", "value": "complaint"}},
                {"id": "n3", "type": "handoff", "config": {"reason": "complaint_branch"}},
                {"id": "n4", "type": "reply", "config": {}},
            ],
            edges=[
                {"source": "n1", "target": "n2"},
                {"source": "n2", "target": "n3", "port": "true"},
                {"source": "n2", "target": "n4", "port": "false"},
            ],
        )
        ex = create_default_executor()
        result = await ex.run(wf, {"user_message": "投诉", "intent": "complaint"})
        assert result.status == "completed"
        assert "n3" in result.visited and "n4" not in result.visited
        assert result.outputs["_handoff"] is True

    @pytest.mark.asyncio
    async def test_condition_false_branch(self):
        wf = WorkflowDef(
            id="wf3",
            nodes=[
                {"id": "n1", "type": "start", "config": {}},
                {"id": "n2", "type": "condition", "config": {
                    "field": "intent", "operator": "eq", "value": "complaint"}},
                {"id": "n3", "type": "handoff", "config": {}},
                {"id": "n4", "type": "reply", "config": {}},
            ],
            edges=[
                {"source": "n1", "target": "n2"},
                {"source": "n2", "target": "n3", "port": "true"},
                {"source": "n2", "target": "n4", "port": "false"},
            ],
        )
        ex = create_default_executor()
        result = await ex.run(wf, {"user_message": "你好", "intent": "greeting", "reply_text": "Hi!"})
        assert result.status == "completed"
        assert "n4" in result.visited and "n3" not in result.visited

    @pytest.mark.asyncio
    async def test_invalid_node_type_rejected(self):
        wf = WorkflowDef(
            id="wf4",
            nodes=[
                {"id": "n1", "type": "start", "config": {}},
                {"id": "n2", "type": "code", "config": {}},  # non-executable
            ],
            edges=[{"source": "n1", "target": "n2"}],
        )
        ex = create_default_executor()
        result = await ex.run(wf, {})
        assert result.status == "invalid"
        assert "not executable" in result.error

    @pytest.mark.asyncio
    async def test_invalid_edge_rejected(self):
        wf = WorkflowDef(
            id="wf5",
            nodes=[{"id": "n1", "type": "start", "config": {}}],
            edges=[{"source": "n1", "target": "ghost"}],
        )
        ex = create_default_executor()
        result = await ex.run(wf, {})
        assert result.status == "invalid"
        assert "ghost" in result.error

    @pytest.mark.asyncio
    async def test_cycle_detected(self):
        async def loop_handler(config, ctx):
            return {"_loop": True}
        ex = WorkflowExecutor({"start": _start, "condition": loop_handler})
        wf = WorkflowDef(
            id="wf6",
            nodes=[
                {"id": "n1", "type": "start", "config": {}},
                {"id": "n2", "type": "condition", "config": {}},  # registered type
            ],
            edges=[
                {"source": "n1", "target": "n2"},
                {"source": "n2", "target": "n2"},  # self-loop
            ],
        )
        result = await ex.run(wf, {})
        assert result.status == "failed"
        assert "max node" in result.error


async def _start(config, ctx):
    return {"_started": True}
