#!/usr/bin/env python3
"""Compare agent-desk (Go/Gin) route surface with kf-agent (FastAPI).

The Go side is parsed statically from internal/bootstrap/{server.go,routes.go}:
  * variable -> prefix bindings from `xxx := app.Group("/api/...")`
  * `registerXxx(group.Group("/sub"), ...)` -> prefix map per register func
  * `group.METHOD("path", handler)` / `group.Any(...)`

The Python side is imported from the live app so generated routers count too.

Usage:
    uv run python scripts/api_coverage.py            # summary + missing list
    uv run python scripts/api_coverage.py --json     # machine readable
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESK = ROOT.parent / "agent-desk"

GROUP_RE = re.compile(r'(\w+)\s*:?=\s*(\w+)\.Group\("([^"]*)"')
REGISTER_RE = re.compile(r"(register\w+)\(\s*(\w+)\.Group\(\"([^\"]*)\"")
ROUTE_RE = re.compile(r'\bgroup\.(GET|POST|PUT|PATCH|DELETE|Any)\("([^"]*)"')
FUNC_RE = re.compile(r"^func\s+(register\w+)\(", re.M)
DIRECT_RE = re.compile(r'\b(\w+)\.(GET|POST|PUT|PATCH|DELETE|Any)\("([^"]*)"')

METHOD_MAP = {"Any": "ANY"}


def normalize(path: str) -> str:
    """Normalize Gin/FastAPI path params and trailing slashes.

    Parameter names are erased (``{id}`` == ``{item_id}``) because the two
    frameworks name path params differently; only the shape matters for coverage.
    """
    path = re.sub(r":(\w+)", r"{\1}", path)
    path = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", path)
    path = re.sub(r"\{[^}]*\}", "{}", path)
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


def parse_go_routes() -> set[tuple[str, str]]:
    server = (DESK / "internal/bootstrap/server.go").read_text()
    routes = (DESK / "internal/bootstrap/routes.go").read_text()

    # variable prefixes declared in addRouter()
    var_prefix: dict[str, str] = {}
    for var, parent, sub in GROUP_RE.findall(server):
        base = var_prefix.get(parent, "")
        var_prefix[var] = normalize(base + sub)

    # register function -> prefix
    func_prefix: dict[str, str] = {}
    for fn, var, sub in REGISTER_RE.findall(server):
        base = var_prefix.get(var, "")
        func_prefix[fn] = normalize(base + sub)

    out: set[tuple[str, str]] = set()

    # direct routes on known groups (health, config, avatars, ws)
    for var, method, path in DIRECT_RE.findall(server):
        if var in var_prefix:
            out.add((METHOD_MAP.get(method, method), normalize(var_prefix[var] + path)))

    # routes inside register* functions
    for block in re.split(r"(?=^func\s)", routes, flags=re.M):
        m = FUNC_RE.match(block)
        if not m:
            continue
        fn = m.group(1)
        prefix = func_prefix.get(fn)
        if prefix is None:
            continue
        for method, path in ROUTE_RE.findall(block):
            out.add((METHOD_MAP.get(method, method), normalize(prefix + path)))

    return out


def parse_python_routes() -> set[tuple[str, str]]:
    sys.path.insert(0, str(ROOT / "src"))
    from kf_agent.main import create_app

    app = create_app()
    out: set[tuple[str, str]] = set()
    for route in app.routes:
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None)
        if not path:
            continue
        if methods:
            for method in methods:
                if method in ("HEAD", "OPTIONS"):
                    continue
                out.add((method, normalize(path)))
        else:  # WebSocketRoute
            out.add(("WS", normalize(path)))
    return out


def matches(go_route: tuple[str, str], py_routes: set[tuple[str, str]]) -> bool:
    method, path = go_route
    if (method, path) in py_routes:
        return True
    # Gin serves websockets over GET; FastAPI registers a WS route.
    if method == "GET" and ("WS", path) in py_routes:
        return True
    # ANY on the Go side matches any implemented verb
    if method == "ANY":
        return any(p == path for _, p in py_routes)
    return False


#: 已从后台管理移除的功能（精简后台）：这些 agent-desk 路由在 kf-agent 中被
#: 有意删除，不计入 missing，否则对齐守卫会一直失败。
REMOVED_PATH_PREFIXES = (
    "/api/dashboard/agent-run",
    "/api/dashboard/agent-eval",
    "/api/dashboard/agent-team-schedule",
    "/api/dashboard/organization",
    "/api/dashboard/channel/wxwork/outbox",
    "/api/dashboard/doc-page",
    "/api/dashboard/support-community",
    "/api/dashboard/support/config",
    "/api/support/doc-page",
    "/api/support/community",
    "/api/webhooks/org-sync",
    "/api/webhooks/dos-org-sync",
)


def _is_intentionally_removed(route: tuple[str, str]) -> bool:
    _, path = route
    return any(path == p or path.startswith(p + "/") for p in REMOVED_PATH_PREFIXES)


def main() -> int:
    go_routes = parse_go_routes()
    py_routes = parse_python_routes()

    missing = sorted(
        r for r in go_routes if not matches(r, py_routes) and not _is_intentionally_removed(r)
    )
    extra = sorted(r for r in py_routes if not any(
        matches(g, {r}) for g in go_routes
    ))

    if "--json" in sys.argv:
        print(json.dumps({
            "go_total": len(go_routes),
            "py_total": len(py_routes),
            "missing": missing,
            "extra": extra,
        }, indent=2, ensure_ascii=False))
        return 0

    print(f"agent-desk routes: {len(go_routes)}")
    print(f"kf-agent routes  : {len(py_routes)}")
    print(f"missing          : {len(missing)}")
    print(f"extra            : {len(extra)}")
    if missing:
        print("\n--- MISSING (method path) ---")
        for method, path in missing:
            print(f"{method:6} {path}")
    if extra:
        print("\n--- EXTRA in kf-agent ---")
        for method, path in extra:
            print(f"{method:6} {path}")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
