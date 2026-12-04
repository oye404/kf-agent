"""M25: RBAC enforcement (P0-1) — a token alone must not grant every endpoint."""

from __future__ import annotations

from kf_agent.auth.rbac import is_allowed, required_permission


def principal(roles=(), permissions=()):
    return {"roles": list(roles), "permissions": list(permissions)}


class TestCatalog:
    def test_known_route_requires_code(self):
        code = required_permission("GET", "/api/dashboard/user/list")
        assert code == "user.view"
        # Trailing slash does not create a second, unguarded path.
        assert required_permission("GET", "/api/dashboard/user/list/") == "user.view"

    def test_method_specific_route(self):
        assert required_permission("POST", "/api/dashboard/user/create") == "user.create"
        # GET on a POST-only path is unlisted → allowed (route would 405 anyway).
        assert required_permission("GET", "/api/dashboard/user/create") is None

    def test_unlisted_route_is_allowed(self):
        assert required_permission("POST", "/api/dashboard/__auth_probe__") is None

    def test_super_admin_bypasses(self):
        allowed, code = is_allowed(
            principal(roles=["super_admin"]), "GET", "/api/dashboard/user/list"
        )
        assert allowed is True
        assert code == "user.view"

    def test_granted_permission_allows(self):
        allowed, _ = is_allowed(
            principal(roles=["cs_user"], permissions=["user.view"]),
            "GET",
            "/api/dashboard/user/list",
        )
        assert allowed is True

    def test_role_defaults_do_not_bypass_db_grants(self):
        # cs_user's built-in catalog includes several permissions, but the API
        # must honour what the database actually granted.
        allowed, code = is_allowed(
            principal(roles=["cs_user"], permissions=[]), "GET", "/api/dashboard/user/list"
        )
        assert allowed is False
        assert code == "user.view"

    def test_unlisted_route_allows_any_token(self):
        allowed, code = is_allowed(principal(), "GET", "/api/health")
        assert allowed is True
        assert code == ""
