"""Generate the built-in permission catalog from agent-desk's Go constants.

The dashboard's menu filtering, role assignment drawer and permission sync all
speak the same codes ("user.view", "ticket.create", …). agent-desk keeps that
catalog as a Go literal list, so the only reliable way to stay in sync is to
parse it rather than retype ~200 entries by hand.

Usage:

    uv run python scripts/gen_permissions.py            # regenerate in place
    uv run python scripts/gen_permissions.py --check    # exit 1 if stale

The generated module (``src/kf_agent/auth/permissions.py``) is committed: the
runtime never depends on the agent-desk checkout being present.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

DEFAULT_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "agent-desk"
    / "internal"
    / "pkg"
    / "constants"
    / "auth.go"
)
OUTPUT = Path(__file__).resolve().parents[1] / "src" / "kf_agent" / "auth" / "permissions.py"

_ROLE_CODES = {
    "RoleCodeSuperAdmin": "super_admin",
    "RoleCodeAdmin": "admin",
    "RoleCodeCsTeamLeader": "cs_team_leader",
    "RoleCodeCsUser": "cs_user",
}

#: 后台精简时有意移除的功能所对应的权限码：生成时跳过，保持生成结果与
#: 提交的 ``permissions.py`` 一致，避免 --check / 一致性守卫误报。
REMOVED_CODES = frozenset(
    {
        "wxworkOutbox.view",
        "wxworkOutbox.update",
        "agentTeamSchedule.view",
        "agentTeamSchedule.create",
        "agentTeamSchedule.update",
        "agentTeamSchedule.delete",
        "agentTeamSchedule.batchGenerate",
        "docPage.view",
        "docPage.create",
        "docPage.update",
        "docPage.delete",
        "supportCommunity.view",
        "supportCommunity.update",
        "supportConfig.view",
        "supportConfig.update",
    }
)

_LITERAL_RE = re.compile(r"(\w+)\s*=\s*Permission\{([^}]*)\}")
_FIELD_RE = re.compile(r"(\w+):\s*(?:\"([^\"]*)\"|(\d+))")


def parse_specs(text: str) -> dict[str, dict]:
    """Parse every ``Name = Permission{...}`` literal into a dict keyed by name."""
    specs: dict[str, dict] = {}
    for name, body in _LITERAL_RE.findall(text):
        spec: dict[str, object] = {}
        for field, quoted, number in _FIELD_RE.findall(body):
            spec[field] = quoted if quoted else int(number)
        if "Code" not in spec:
            continue
        specs[name] = {
            "code": spec.get("Code", ""),
            "name": spec.get("Name", ""),
            "type": spec.get("Type", "api"),
            "groupName": spec.get("GroupName", ""),
            "method": spec.get("Method", "ANY"),
            "apiPath": spec.get("APIPath", ""),
            "sortNo": int(spec.get("SortNo", 0) or 0),
        }
    return specs


def parse_order(text: str) -> list[str]:
    """Constant names in ``var Permissions = []Permission{...}`` order."""
    start = text.index("var Permissions = []Permission{")
    end = text.index("\n}", start)
    return re.findall(r"^\s*(Permission\w+),\s*$", text[start:end], re.MULTILINE)


def parse_role_permissions(text: str) -> dict[str, list[str]]:
    """Role code → permission constant names, from the ``RolePermissions`` map."""
    start = text.index("var RolePermissions = map[string][]Permission{")
    body = text[start:]
    result: dict[str, list[str]] = {}
    current: str | None = None
    for raw in body.splitlines()[1:]:
        line = raw.strip()
        if line.startswith("}"):
            if current and line == "},":
                current = None
                continue
            if line == "}":
                break
            continue
        match = re.match(r"(RoleCode\w+):\s*(.*)$", line)
        if not match:
            names = re.findall(r"\bPermission\w+\b", line)
            if current and names:
                result[current].extend(names)
            continue
        role_key, rest = match.group(1), match.group(2).strip()
        current = _ROLE_CODES.get(role_key, role_key)
        result[current] = []
        if rest.startswith("Permissions"):
            # Super admin gets the whole catalog.
            result[current] = ["*"]
        else:
            names = re.findall(r"\bPermission\w+\b", rest)
            result[current].extend(names)
    return result


def render(specs: dict[str, dict], order: list[str], roles: dict[str, list[str]]) -> str:
    removed_names = {
        name for name, spec in specs.items() if spec["code"] in REMOVED_CODES
    }
    missing = [name for name in order if name not in specs]
    if missing:
        raise SystemExit(f"permission list references unknown constants: {missing[:5]}")
    order = [name for name in order if name not in removed_names]

    lines = [
        '"""内置权限目录——**本文件由脚本生成，请勿手工修改**。',
        "",
        "数据来源：agent-desk 的 ``internal/pkg/constants/auth.go``。",
        "重新生成命令：``uv run python scripts/gen_permissions.py``。",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from typing import Any",
        "",
        "#: 有序的权限定义。``code`` 会被前端存进会话，用于与 ``requiredPermission`` 比对；",
        "#: ``apiPath``/``method`` 标明该权限守卫的是哪个接口。",
        "PERMISSIONS: tuple[dict[str, Any], ...] = (",
    ]
    for name in order:
        spec = specs[name]
        lines.append(
            "    {"
            f'"code": "{spec["code"]}", '
            f'"name": "{spec["name"]}", '
            f'"type": "{spec["type"]}", '
            f'"groupName": "{spec["groupName"]}", '
            f'"method": "{spec["method"]}", '
            f'"apiPath": "{spec["apiPath"]}", '
            f'"sortNo": {spec["sortNo"]}'
            "},"
        )
    lines.append(")")
    lines.append("")
    lines.append("#: 角色码 → 已授予的权限码（``super_admin`` 覆盖整个目录）。")
    lines.append("ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {")
    for role, names in roles.items():
        if names == ["*"]:
            lines.append(f'    "{role}": tuple(p["code"] for p in PERMISSIONS),')
            continue
        codes = [
            specs[n]["code"]
            for n in names
            if n in specs and n not in removed_names
        ]
        rendered = ", ".join(f'"{code}"' for code in codes)
        lines.append(f'    "{role}": ({rendered},),')
    lines.append("}")
    lines.append("")
    lines.append("PERMISSION_BY_CODE: dict[str, dict[str, Any]] = {")
    lines.append('    p["code"]: p for p in PERMISSIONS')
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gen_permissions", description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--check", action="store_true", help="verify the file is current")
    args = parser.parse_args(argv)

    if not args.source.exists():
        print(f"source not found: {args.source}", file=sys.stderr)
        return 2

    text = args.source.read_text(encoding="utf-8")
    rendered = render(parse_specs(text), parse_order(text), parse_role_permissions(text))

    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != rendered:
            print("permission catalog is stale — run scripts/gen_permissions.py")
            return 1
        print("permission catalog is up to date")
        return 0

    OUTPUT.write_text(rendered, encoding="utf-8")
    count = rendered.count('"code": "')
    print(f"wrote {OUTPUT} ({count} permissions)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
