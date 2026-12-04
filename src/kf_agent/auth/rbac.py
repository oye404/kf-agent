"""后台请求的基于角色的访问控制。

背景：权限目录（``auth/permissions.py``）以前只是被**读取**——塞进登录响应用于
让前端隐藏按钮，但接口本身接受任何有效的员工令牌。也就是说
"看不到按钮"并不等于"调不了接口"，只要手上有令牌就能直接请求。

这个模块把权限目录变成真正的执行判定：

* 用 ``(方法, 路径)`` 精确匹配目录条目；
* 未登记的接口默认放行（目录只覆盖 agent-desk 的受保护路由，
  一律拒绝会把后来新增的处理函数全部锁死）；
* ``super_admin`` 直接跳过检查，与 agent-desk 行为一致。
"""

from __future__ import annotations

from typing import Any

from kf_agent.auth.permissions import PERMISSIONS, ROLE_PERMISSIONS

SUPER_ROLE = "super_admin"

#: ``(方法, apiPath)`` → 权限码。启动时构建一次，路径做去尾斜杠归一。
_API_INDEX: dict[tuple[str, str], str] = {}
for _spec in PERMISSIONS:
    _path = str(_spec.get("apiPath") or "").rstrip("/")
    if not _path:
        continue
    _API_INDEX[(str(_spec.get("method") or "ANY").upper(), _path)] = str(_spec["code"])


def required_permission(method: str, path: str) -> str | None:
    """返回守卫该方法+路径的权限码，未登记则返回 None。"""
    method = (method or "GET").upper()
    path = (path or "").rstrip("/")
    # 先按具体方法匹配，再退到 "ANY" 通配条目。
    return _API_INDEX.get((method, path)) or _API_INDEX.get(("ANY", path))


def permissions_for_roles(roles: list[str] | tuple[str, ...]) -> set[str]:
    """把角色列表折算成权限码集合（多个角色的权限取并集）。"""
    granted: set[str] = set()
    for role in roles:
        granted.update(ROLE_PERMISSIONS.get(role, ()))
    return granted


def is_allowed(principal: dict[str, Any], method: str, path: str) -> tuple[bool, str]:
    """判断主体能否调用该接口。

    返回 ``(是否允许, 所需权限码)``。接口未登记时所需权限码为空字符串，
    调用方据此可以记录"这里其实没做任何校验"。
    """
    code = required_permission(method, path)
    if code is None:
        return True, ""
    roles = list(principal.get("roles") or [])
    if SUPER_ROLE in roles:
        return True, code
    # 只认数据库里实际授予的权限：迁移脚本 0006 会种入内置角色的授权，
    # 管理员撤掉某一项后，接口就应该真的拒绝——这里绝不能退回"按角色硬编码"。
    if code in set(principal.get("permissions") or []):
        return True, code
    return False, code


__all__ = ["is_allowed", "permissions_for_roles", "required_permission"]
