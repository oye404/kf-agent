"""认证服务（补齐 P1 阶段的缺口）。

为后台提供基于 JWT 的登录。兼容两种密码存储形态：开发种子数据里的明文，
以及生产环境的 bcrypt 哈希。返回结构对应前端 ``web/lib/auth.ts`` 的约定。

关于"会话"的一层设计：JWT 本身一经签发就无法撤回，但真实业务里必须支持
"退出登录立即失效"和"管理员踢人"。做法是登录时额外落一条会话记录，
把会话 id 写进令牌的 ``sid`` 声明；中间件每个请求都回查该会话是否仍有效。
于是令牌虽然还没到期，也能被即时作废。
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.config import settings
from kf_agent.models.user import (
    LoginCredentialLog,
    LoginSession,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)

ALGORITHM = "HS256"

#: ``t_login_session.status`` 的取值含义。
SESSION_ACTIVE = 0      # 有效
SESSION_LOGGED_OUT = 1  # 用户主动退出
SESSION_REVOKED = 2     # 被管理员吊销
SESSION_EXPIRED = 3     # 已过期


def verify_password(plain: str, stored: str, salt: str = "") -> bool:
    """校验密码：bcrypt 哈希走 bcrypt，否则按明文比对（兼容开发种子数据）。

    不直接用 passlib 而调用 bcrypt 原生接口，是因为 passlib 在
    bcrypt >= 4.1 时读取 ``__about__`` 属性会报错，属于已知不兼容问题。

    注意截断到 72 字节：bcrypt 算法本身只处理前 72 字节，超长部分会被静默忽略；
    这里显式截断是为了让"注册时设的密码"与"登录时校验的密码"用同一段字节，
    避免出现长密码校验行为不一致的隐蔽 bug。
    """
    if not stored:
        return False
    # bcrypt 哈希以 $2 开头，据此判断存储形态。
    if stored.startswith("$2"):
        try:
            import bcrypt

            return bcrypt.checkpw(plain.encode("utf-8")[:72], stored.encode("utf-8"))
        except (ValueError, TypeError):
            return False
    # 开发种子数据：明文存储。
    return plain == stored


def hash_password(plain: str) -> str:
    """用 bcrypt 生成密码哈希（新用户创建与改密时使用）。"""
    import bcrypt

    return bcrypt.hashpw(plain.encode("utf-8")[:72], bcrypt.gensalt()).decode("utf-8")


def create_access_token(data: dict[str, Any], ttl_hours: int | None = None) -> str:
    """签发 JWT 访问令牌，自动附加过期时间。"""
    to_encode = data.copy()
    expire = datetime.now(UTC) + timedelta(
        hours=ttl_hours or settings.auth_token_ttl_hours
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.auth_secret_key, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any] | None:
    """解码并校验 JWT，无效或已过期返回 None。

    校验内容包括签名与 exp，因此调用方拿到非 None 就可以认为"令牌本身可信"，
    但仍需另行确认对应的会话没有被吊销。
    """
    try:
        return jwt.decode(token, settings.auth_secret_key, algorithms=[ALGORITHM])
    except JWTError:
        return None


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _load_user_context(self, user: User) -> tuple[list[str], list[str]]:
        """查用户的角色码与权限码。

        权限是通过"用户 -> 角色 -> 角色权限 -> 权限"四跳 join 出来的，
        不做任何缓存：权限随时可能被管理员调整，缓存会让改动延迟生效。
        这条查询走的是小表 join，成本可以接受。
        """
        roles_result = await self.session.execute(
            select(Role.code)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user.id)
        )
        roles = list(roles_result.scalars().all())

        perms_result = await self.session.execute(
            select(Permission.code)
            .join(RolePermission, Permission.id == RolePermission.permission_id)
            .join(UserRole, UserRole.role_id == RolePermission.role_id)
            .where(UserRole.user_id == user.id)
        )
        permissions = list(perms_result.scalars().all())
        return roles, permissions

    async def load_user_scope(self, user: User) -> tuple[list[str], list[str]]:
        """对外暴露的角色与权限查询（鉴权中间件使用）。"""
        return await self._load_user_context(user)

    def build_session(
        self, user: User, roles: list[str], permissions: list[str], token: str
    ) -> dict[str, Any]:
        """组装符合前端约定的 AuthSession 结构。"""
        ttl = settings.auth_token_ttl_hours
        return {
            "accessToken": token,
            "expiresAt": (datetime.now(UTC) + timedelta(hours=ttl)).isoformat(),
            "user": {
                "id": user.id,
                "username": user.username,
                "nickname": user.nickname,
                "avatar": user.avatar or "",
                "email": user.email,
                "userType": user.user_type,
                "status": user.status,
                "roles": roles,
            },
            "permissions": permissions,
            "roles": roles,
        }

    async def login(
        self,
        username: str,
        password: str,
        *,
        ip: str = "",
        user_agent: str = "",
    ) -> dict[str, Any] | None:
        """用户名密码登录，成功返回会话结构，失败返回 None。

        登录成功会开一条 ``t_login_session`` 记录，其 key 以 ``sid`` 身份写进令牌；
        中间件每个请求都会校验它——这正是"登出/吊销能在令牌到期前生效"的机制来源。

        失败路径也会写一条凭证日志：登录失败记录是排查撞库与暴力破解的唯一依据，
        不能只在成功时留痕。
        """
        result = await self.session.execute(
            select(User).where(User.username == username, User.status == 0)
        )
        user = result.scalar_one_or_none()
        if not user or not verify_password(password, user.password, user.password_salt):
            await self._log_credential(
                None,
                username=username,
                action="login",
                success=False,
                ip=ip,
                user_agent=user_agent,
                message="用户名或密码错误",
            )
            return None

        user.last_login_at = datetime.now(UTC)
        user.last_login_ip = (ip or "")[:64]
        roles, permissions = await self._load_user_context(user)

        now = datetime.now(UTC)
        ttl = settings.auth_token_ttl_hours
        session_key = uuid.uuid4().hex
        login_session = LoginSession(
            session_key=session_key,
            user_id=user.id,
            token_id=secrets.token_hex(8),
            login_ip=(ip or "")[:64],
            user_agent=(user_agent or "")[:512],
            login_at=now,
            last_active_at=now,
            expires_at=now + timedelta(hours=ttl),
            status=SESSION_ACTIVE,
        )
        self.session.add(login_session)
        await self._log_credential(
            user,
            username=username,
            action="login",
            success=True,
            ip=ip,
            user_agent=user_agent,
            session_key=session_key,
        )
        token = create_access_token(
            {
                "sub": str(user.id),
                "user_id": user.id,
                "username": user.username,
                "roles": roles,
                "sid": session_key,
            }
        )
        auth_session = self.build_session(user, roles, permissions, token)
        auth_session["sessionKey"] = session_key
        return auth_session

    async def _log_credential(
        self,
        user: User | None,
        *,
        username: str,
        action: str,
        success: bool,
        ip: str = "",
        user_agent: str = "",
        session_key: str = "",
        message: str = "",
    ) -> None:
        """写一条登录凭证审计日志。

        注意失败场景下 ``user`` 可能为 None（用户名根本不存在），
        此时 ``user_id`` 记 0；后续靠 ``username`` 字段关联排查。
        所有字符串字段都按列定义的长度截断，避免超长 user-agent 把插入打挂。
        """
        self.session.add(
            LoginCredentialLog(
                user_id=user.id if user is not None else 0,
                username=(username or "")[:64],
                session_key=session_key[:64],
                action=action[:32],
                credential_type="password",
                success=success,
                login_ip=(ip or "")[:64],
                user_agent=(user_agent or "")[:512],
                message=message[:256],
            )
        )
        await self.session.flush()

    async def session_active(self, session_key: str) -> bool:
        """判断会话是否存在、仍有效且未过期。"""
        if not session_key:
            return False
        row = (
            await self.session.execute(
                select(LoginSession).where(LoginSession.session_key == session_key).limit(1)
            )
        ).scalar_one_or_none()
        if row is None or row.status != SESSION_ACTIVE:
            return False
        expires_at = row.expires_at
        if expires_at is not None:
            # 驱动可能返回不带时区的时间；统一按 UTC 解释后再比较。
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at <= datetime.now(UTC):
                return False
        return True

    async def revoke_session(
        self, session_key: str, *, actor_id: int = 0, reason: str = "revoked"
    ) -> bool:
        """吊销单个会话，返回是否真的吊销成功（不存在或已失效时为 False）。"""
        return await self._close_sessions(
            [session_key], actor_id=actor_id, reason=reason, status=SESSION_REVOKED
        )

    async def revoke_sessions_for_user(self, user_id: int, *, actor_id: int = 0) -> int:
        """吊销某用户的全部活跃会话（停用账号、改密后强制下线等场景）。"""
        keys = (
            await self.session.execute(
                select(LoginSession.session_key).where(
                    LoginSession.user_id == int(user_id),
                    LoginSession.status == SESSION_ACTIVE,
                )
            )
        ).scalars().all()
        if not keys:
            return 0
        await self._close_sessions(
            list(keys), actor_id=actor_id, reason="revoked_by_admin", status=SESSION_REVOKED
        )
        return len(keys)

    async def logout(self, session_key: str, *, actor_id: int = 0) -> bool:
        """主动退出登录。"""
        return await self._close_sessions(
            [session_key], actor_id=actor_id, reason="logout", status=SESSION_LOGGED_OUT
        )

    async def _close_sessions(
        self, keys: list[str], *, actor_id: int, reason: str, status: int
    ) -> bool:
        """批量关闭会话并补写凭证日志。

        只处理当前状态为 ACTIVE 的行：重复吊销不应该把已吊销的记录
        改成"已退出登录"，否则审计轨迹会失真。
        """
        keys = [k for k in keys if k]
        if not keys:
            return False
        rows = (
            await self.session.execute(
                select(LoginSession).where(
                    LoginSession.session_key.in_(keys),
                    LoginSession.status == SESSION_ACTIVE,
                )
            )
        ).scalars().all()
        now = datetime.now(UTC)
        for row in rows:
            row.status = status
            row.revoked_at = now
            row.revoked_by = actor_id or None
            self.session.add(
                LoginCredentialLog(
                    user_id=row.user_id,
                    username="",
                    session_key=row.session_key,
                    action=reason[:32],
                    credential_type="password",
                    success=True,
                    login_ip=row.login_ip,
                    user_agent=row.user_agent,
                )
            )
        if rows:
            await self.session.flush()
        return bool(rows)

    async def get_session_by_token(self, token: str) -> dict[str, Any] | None:
        """按令牌还原会话结构（用于刷新页面时恢复登录态）。"""
        payload = decode_access_token(token)
        if not payload or not payload.get("user_id"):
            return None
        sid = str(payload.get("sid") or "")
        # 令牌有效不代表会话有效：被吊销后令牌仍能解码通过，必须回查。
        if sid and not await self.session_active(sid):
            return None
        result = await self.session.execute(
            select(User).where(User.id == payload["user_id"], User.status == 0)
        )
        user = result.scalar_one_or_none()
        if not user:
            return None
        roles, permissions = await self._load_user_context(user)
        auth_session = self.build_session(user, roles, permissions, token)
        if sid:
            auth_session["sessionKey"] = sid
        return auth_session
