"""数据库引擎与会话管理（SQLAlchemy 2.0 异步版）。

协程模型要点：引擎与会话工厂都是进程级单例，通过连接池复用连接；
每个请求各自开一个 ``AsyncSession``，绝不共享。会话不是并发安全的，
共享会导致事务互相干扰、提交时机错乱。

事务边界由这里的上下文管理器统一负责：正常结束提交，异常回滚。
业务代码里不要自己 commit，否则会与上层的事务管理打架。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from kf_agent.config import settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """惰性创建全局引擎。

    连接池参数来自配置：``pool_size`` 是常驻连接数，``max_overflow`` 是
    高峰期允许的溢出连接。两者之和就是单进程对数据库的最大并发连接数，
    部署多个副本时要按副本数重新核算，否则容易打满数据库的连接上限。
    """
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            echo=settings.debug,   # 调试模式下打印 SQL，生产环境务必关闭
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """惰性创建会话工厂。

    ``expire_on_commit=False`` 是刻意设置的：默认行为会在提交后让所有 ORM 对象
    过期，此后访问任何属性都会触发一次新的查询。异步场景下这种"隐式 IO"
    极易落在已关闭的会话上并抛错，因此关闭该行为，让提交后仍可直接读属性。
    """
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factory


@asynccontextmanager
async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """手动使用的会话上下文（``async with`` 形式）。

    适合脚本、后台任务等不走 FastAPI 依赖注入的场景。
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖注入用的会话，提交/回滚行为同上。

    这是路由里最常见的形式：``session: AsyncSession = Depends(get_db)``。
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
