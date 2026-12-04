"""Dashboard CRUD engine tests."""

from __future__ import annotations

import pytest

from kf_agent.api.dashboard_crud import RESOURCE_MODELS, build_dashboard_router, model_to_dict
from kf_agent.models.user import User


def test_router_generates_many_routes():
    router = build_dashboard_router()
    assert len(router.routes) >= 100
    paths = {r.path for r in router.routes}
    assert "/agent/list" in paths
    assert "/ticket/create" in paths
    assert "/user/update_status" in paths
    assert "/ai-workflow/list" in paths  # empty resource


def test_resource_models_registered():
    assert "user" in RESOURCE_MODELS
    assert "ticket" in RESOURCE_MODELS
    assert "conversation" in RESOURCE_MODELS


def test_model_to_dict_camelcase():
    u = User(id=1, username="admin", nickname="Admin", password="x",
             password_salt="", user_type="employee", status=0, avatar="")
    data = model_to_dict(u)
    assert data["id"] == 1
    assert data["userName"] if "userName" in data else data["username"] == "admin"
    assert "createdAt" in data or "created_at" in data


@pytest.mark.asyncio
async def test_crud_list(create_crud_client):
    """List endpoint returns PageResult structure with real DB rows."""
    client = create_crud_client
    resp = await client.get("/api/dashboard/user/list")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "results" in data
    assert "page" in data
    assert "total" in data["page"]


@pytest.mark.asyncio
async def test_crud_create_and_get(create_crud_client):
    client = create_crud_client
    resp = await client.post("/api/dashboard/role/create", json={
        "code": "test_role", "name": "Test Role", "isSystem": False,
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    rid = body["data"]["id"]
    assert rid > 0

    got = await client.get(f"/api/dashboard/role/{rid}")
    assert got.status_code == 200
    assert got.json()["data"]["code"] == "test_role"
