#!/usr/bin/env python3
"""全新环境一次性引导：建表 + 管理员 + 角色权限目录。

背景：``alembic/versions/`` 已于 2026-11 折叠为单个单租户基线迁移
（0001_single_tenant_baseline，内部就是 ``Base.metadata.create_all``），
但迁移只建表不种数据。本脚本针对**空的** ``kf_agent`` 库执行：

1. create_all 建全部表（幂等，checkfirst）——与基线迁移同一机制；
2. 插入 3 个内置角色与 admin 管理员（密码 ``KfAgent@2026``，与 README/docker
   compose/脚本一致，上线前务必修改）；
3. 复用 ``/api/dashboard/permission/sync`` 的同一份实现灌权限目录并授权内置角色。

用法::

    uv run python scripts/bootstrap_admin.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from kf_agent.config import settings  # noqa: E402
from kf_agent.models import Base, Role, User, UserRole  # noqa: E402

# 与 alembic 0001 种子一致的 bcrypt 哈希（明文：KfAgent@2026）。
ADMIN_PASSWORD_HASH = "$2b$12$6c34ZkJuFLBrtXjNAplqLuWIR0YJ8LyPPebMnyU7S2TBi06CXBZIi"

ROLES = (
    ("super_admin", "Super Admin", True, 0),
    ("admin", "Admin", True, 1),
    ("agent", "Agent", True, 2),
)


async def main() -> int:
    # 1) 建表：create_all 需要 sync engine（DDL 走 psycopg2）。
    from sqlalchemy import create_engine

    sync_url = settings.database_url.replace("+asyncpg", "+psycopg2")
    sync_engine = create_engine(sync_url)
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()
    print(f"create_all done: {len(Base.metadata.sorted_tables)} tables")

    # 2) 角色 + 管理员。
    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        for code, name, is_system, sort_no in ROLES:
            exists = (
                await session.execute(select(Role).where(Role.code == code))
            ).scalars().first()
            if exists is None:
                session.add(Role(code=code, name=name, is_system=is_system, sort_no=sort_no, status=0))
        await session.flush()

        admin = (
            await session.execute(select(User).where(User.username == "admin"))
        ).scalars().first()
        if admin is None:
            admin = User(
                username="admin",
                nickname="Administrator",
                password=ADMIN_PASSWORD_HASH,
                password_salt="",
                user_type="employee",
                status=0,
            )
            session.add(admin)
            await session.flush()

        super_admin = (
            await session.execute(select(Role).where(Role.code == "super_admin"))
        ).scalars().first()
        if super_admin is not None:
            bound = (
                await session.execute(
                    select(UserRole).where(
                        UserRole.user_id == admin.id, UserRole.role_id == super_admin.id
                    )
                )
            ).scalars().first()
            if bound is None:
                session.add(UserRole(user_id=admin.id, role_id=super_admin.id))
        await session.commit()
        print("roles + admin seeded (admin / KfAgent@2026)")

        # 3) 权限目录：直接复用看板端点的同一份幂等实现。
        from kf_agent.api.dashboard_extra import permission_sync

        result = await permission_sync(session)
        await session.commit()
        print("permission sync:", result.data)
    await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
