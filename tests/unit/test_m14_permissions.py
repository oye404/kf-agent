"""M14: built-in permission catalog, role grants and the joined projections.

The dashboard's menus, role drawer and user list are all driven by permission
**codes**. Three things can silently rot here:

* the catalog drifting from agent-desk (the codes the web client hardcodes),
* ``permission/sync`` not being idempotent (duplicate grants on every click),
* the role/user endpoints returning flat rows, so the drawer opens empty and
  saving then *replaces* the permission set — wiping what it failed to show.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

from kf_agent.auth.permissions import PERMISSION_BY_CODE, PERMISSIONS, ROLE_PERMISSIONS

ROOT = Path(__file__).resolve().parents[2]
NAV = ROOT / "web" / "lib" / "navigation.tsx"


def _client_required_permissions() -> set[str]:
    text = NAV.read_text(encoding="utf-8")
    return set(re.findall(r'requiredPermission:\s*"([^"]+)"', text))


# ------------------------------------------------------------------- catalog
def test_catalog_is_not_empty_and_codes_are_unique():
    codes = [p["code"] for p in PERMISSIONS]
    assert len(codes) > 80
    assert len(codes) == len(set(codes))


def test_catalog_covers_every_permission_the_web_client_requires():
    """A missing code means that menu entry is invisible to every non-super-admin."""
    required = _client_required_permissions()
    assert required, "navigation.tsx no longer declares requiredPermission?"
    missing = sorted(required - set(PERMISSION_BY_CODE))
    assert missing == []


def test_role_grants_reference_known_permissions():
    known = set(PERMISSION_BY_CODE)
    for role, codes in ROLE_PERMISSIONS.items():
        unknown = sorted(set(codes) - known)
        assert unknown == [], f"{role} grants unknown codes: {unknown[:5]}"


def test_super_admin_holds_the_whole_catalog():
    assert set(ROLE_PERMISSIONS["super_admin"]) == set(PERMISSION_BY_CODE)


def test_generated_catalog_matches_agent_desk_source():
    """Guard against hand-editing the generated file."""
    spec = importlib.util.spec_from_file_location(
        "gen_permissions", ROOT / "scripts" / "gen_permissions.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    if not module.DEFAULT_SOURCE.exists():
        pytest.skip("agent-desk checkout not available")
    text = module.DEFAULT_SOURCE.read_text(encoding="utf-8")
    rendered = module.render(
        module.parse_specs(text), module.parse_order(text), module.parse_role_permissions(text)
    )
    assert rendered == module.OUTPUT.read_text(encoding="utf-8")


# -------------------------------------------------------------- sync endpoint
@pytest.mark.asyncio
async def test_permission_sync_is_idempotent(create_crud_client):
    client = create_crud_client
    first = (await client.post("/api/dashboard/permission/sync")).json()
    assert first["success"] is True
    assert first["data"]["created"] == len(PERMISSIONS)

    second = (await client.post("/api/dashboard/permission/sync")).json()
    assert second["data"]["created"] == 0
    assert second["data"]["updated"] == 0
    assert second["data"]["rolePermissionsAdded"] == 0
    assert second["data"]["total"] == len(PERMISSIONS)


@pytest.mark.asyncio
async def test_permission_sync_grants_builtin_roles(create_crud_client):
    client = create_crud_client
    for code, name in (
        ("super_admin", "Super Admin"),
        ("admin", "Admin"),
        ("cs_team_leader", "Lead"),
        ("cs_user", "Agent"),
    ):
        await client.post(
            "/api/dashboard/role/create",
            json={"code": code, "name": name, "isSystem": True, "sortNo": 0},
        )

    first = (await client.post("/api/dashboard/permission/sync")).json()
    expected = sum(len(codes) for codes in ROLE_PERMISSIONS.values())
    assert first["data"]["rolePermissionsAdded"] == expected

    # ... and a second run adds nothing.
    second = (await client.post("/api/dashboard/permission/sync")).json()
    assert second["data"]["rolePermissionsAdded"] == 0


@pytest.mark.asyncio
async def test_permission_list_exposes_sort_and_status(create_crud_client):
    client = create_crud_client
    await client.post("/api/dashboard/permission/sync")
    payload = (
        await client.post("/api/dashboard/permission/list", json={"page": 1, "limit": 5})
    ).json()
    row = payload["data"]["results"][0]
    for key in ("code", "groupName", "apiPath", "method", "sortNo", "status", "isBuiltin"):
        assert key in row, key
    assert payload["data"]["page"]["total"] == len(PERMISSIONS)


# ------------------------------------------------------- role / user projection
@pytest.mark.asyncio
async def test_role_detail_returns_granted_permission_codes(create_crud_client):
    client = create_crud_client
    await client.post("/api/dashboard/permission/sync")
    role = (
        await client.post(
            "/api/dashboard/role/create",
            json={"code": "auditor", "name": "Auditor", "isSystem": False, "sortNo": 0},
        )
    ).json()["data"]

    perms = (
        await client.post("/api/dashboard/permission/list", json={"page": 1, "limit": 3})
    ).json()["data"]["results"]
    ids = [p["id"] for p in perms]

    assigned = await client.post(
        "/api/dashboard/role/assign_permission",
        json={"id": role["id"], "permissionIds": ids + ids},  # duplicates on purpose
    )
    assert assigned.json()["data"]["permissionIds"] == ids

    detail = (await client.get(f"/api/dashboard/role/{role['id']}")).json()["data"]
    assert sorted(detail["permissions"]) == sorted(p["code"] for p in perms)
    assert detail["code"] == "auditor"


@pytest.mark.asyncio
async def test_assign_permission_drops_unknown_ids(create_crud_client):
    client = create_crud_client
    role = (
        await client.post(
            "/api/dashboard/role/create",
            json={"code": "temp", "name": "Temp", "isSystem": False, "sortNo": 0},
        )
    ).json()["data"]

    result = (
        await client.post(
            "/api/dashboard/role/assign_permission",
            json={"id": role["id"], "permissionIds": [999999]},
        )
    ).json()["data"]
    assert result["permissionIds"] == []
    assert result["skipped"] == 1


@pytest.mark.asyncio
async def test_user_list_and_detail_embed_roles(create_crud_client):
    client = create_crud_client
    role = (
        await client.post(
            "/api/dashboard/role/create",
            json={"code": "cs_user", "name": "Agent", "isSystem": True, "sortNo": 0},
        )
    ).json()["data"]
    user = (
        await client.post(
            "/api/dashboard/user/create",
            json={
                "username": "alice",
                "nickname": "Alice",
                "password": "Secret123!",
                "userType": "employee",
            },
        )
    ).json()["data"]
    user_id = user.get("id") or user.get("userId")

    assigned = (
        await client.post(
            "/api/dashboard/user/assign_role",
            json={"id": user_id, "roleIds": [role["id"], role["id"]]},
        )
    ).json()["data"]
    assert assigned["roleIds"] == [role["id"]]

    listing = (await client.get("/api/dashboard/user/list")).json()["data"]["results"]
    alice = next(u for u in listing if u["username"] == "alice")
    assert [r["code"] for r in alice["roles"]] == ["cs_user"]
    # Credentials must never leak through the projection.
    assert "password" not in alice and "passwordSalt" not in alice

    detail = (await client.get(f"/api/dashboard/user/{user_id}")).json()["data"]
    assert [r["code"] for r in detail["roles"]] == ["cs_user"]
    assert isinstance(detail["permissions"], list)


@pytest.mark.asyncio
async def test_role_list_returns_permissions(create_crud_client):
    client = create_crud_client
    await client.post("/api/dashboard/permission/sync")
    role = (
        await client.post(
            "/api/dashboard/role/create",
            json={"code": "viewer", "name": "Viewer", "isSystem": False, "sortNo": 0},
        )
    ).json()["data"]
    perms = (
        await client.post("/api/dashboard/permission/list", json={"page": 1, "limit": 2})
    ).json()["data"]["results"]
    await client.post(
        "/api/dashboard/role/assign_permission",
        json={"id": role["id"], "permissionIds": [p["id"] for p in perms]},
    )

    listing = (await client.get("/api/dashboard/role/list")).json()["data"]["results"]
    row = next(item for item in listing if item["code"] == "viewer")
    assert sorted(row["permissions"]) == sorted(p["code"] for p in perms)
    assert row["permissionsCount"] == len(perms)


@pytest.mark.asyncio
async def test_static_list_routes_are_not_shadowed_by_detail_routes(create_crud_client):
    """A ``/{id}`` route registered too early swallows ``/list`` and friends."""
    client = create_crud_client
    await client.post("/api/dashboard/permission/sync")
    for path in (
        "/api/dashboard/role/list",
        "/api/dashboard/role/list_all",
        "/api/dashboard/user/list",
        "/api/dashboard/user/list_all",
        "/api/dashboard/customer/list",
        "/api/dashboard/channel/list",
        "/api/dashboard/conversation/list",
        "/api/dashboard/ticket/list",
        "/api/dashboard/ai-agent/list",
        "/api/dashboard/ai-agent/list_all",
        "/api/dashboard/notification/list",
        "/api/dashboard/ai-config/list",
        "/api/dashboard/company/list",
        "/api/dashboard/quick-reply/list",
        "/api/dashboard/skill-definition/list",
        "/api/dashboard/agent-team/list",
    ):
        payload = (await client.get(path)).json()
        assert payload["success"] is True, f"{path} -> {payload.get('message')}"


@pytest.mark.asyncio
async def test_user_assign_role_rejects_unknown_role(create_crud_client):
    client = create_crud_client
    user = (
        await client.post(
            "/api/dashboard/user/create",
            json={"username": "bob", "nickname": "Bob", "password": "x", "userType": "employee"},
        )
    ).json()["data"]
    user_id = user.get("id") or user.get("userId")
    result = (
        await client.post(
            "/api/dashboard/user/assign_role", json={"id": user_id, "roleIds": [424242]}
        )
    ).json()["data"]
    assert result["roleIds"] == []
    assert result["skipped"] == 1
