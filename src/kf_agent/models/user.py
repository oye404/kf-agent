"""用户、RBAC 权限与登录会话。

账号体系只有一层：``User`` 是全局账号（用户名/邮箱/手机号唯一）。
RBAC 是经典三角：用户—角色—权限，``UserRole`` / ``RolePermission`` 两张纯关联表
没有审计列，因为它们的变更本身意义有限，真正的操作审计在 ``LoginCredentialLog``
与后台操作日志里。

会话吊销是这里的关键设计：JWT 里携带 ``session_key``，登录态是否有效以数据库中的
``LoginSession`` 行为准。这样"踢下线"只要把该行标记为吊销，即使 token 在密码学上
仍然有效，也立即失效。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class User(Base, AuditMixin):
    """全局账号。用户名/邮箱/手机号均唯一，任一可作为登录凭据。"""

    __tablename__ = "t_user"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    nickname: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    email: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    mobile: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    password: Mapped[str] = mapped_column(String(128), nullable=False)
    # 密码盐；与 password 一起参与摘要计算，不可单独更换。
    password_salt: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 账号类型：user（客户）/ employee（员工，可进后台）。
    user_type: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    # 状态：0=正常，1=禁用，2=已删除（软删除）
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avatar: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 软删除时间；与 status=2 配合，保留账号以便审计追溯。
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Role(Base, AuditMixin):
    """角色。``code`` 唯一且是权限判定的依据，``is_system`` 标记内置角色（不可删）。"""

    __tablename__ = "t_role"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 内置角色：系统初始化时写入，业务侧不允许删除。
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Permission(Base, AuditMixin):
    """权限点，可表示菜单、按钮或 API。

    ``type`` 决定用哪组字段：menu 用 ``path``，button 用 ``code``，api 用
    ``method`` + ``api_path``。``parent_id=0`` 表示顶级节点，据此拼出菜单树。
    """

    __tablename__ = "t_permission"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 权限类型：menu / button / api
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 分组名，用于后台权限配置页归类展示。
    group_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 父节点 ID；0 为顶级。
    parent_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 前端路由路径（menu 类型使用）。
    path: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    # HTTP 方法（api 类型使用）。
    method: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    api_path: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 内置权限点：随代码初始化，不允许在后台删除。
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class UserRole(Base):
    """用户与角色的关联。"""

    __tablename__ = "t_user_role"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    role_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)


class RolePermission(Base):
    """角色与权限点的关联。"""

    __tablename__ = "t_role_permission"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    role_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    permission_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)


class LoginSession(Base, AuditMixin):
    """一次后台登录会话（对应 agent-desk 的 ``t_login_session``）。

    JWT 中携带会话键，因此吊销这一行即可让该设备立刻下线——即便 token 本身在密码
    学上仍然有效。没有这张表时，"会话列表/强制下线"只能删掉展示行，token 照常可用。
    """

    __tablename__ = "t_login_session"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 写进 JWT 的会话键，唯一；校验时据此回查本行是否已吊销/过期。
    session_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 令牌 ID（jti），用于按令牌维度吊销。
    token_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    login_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    user_agent: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 吊销时间；非空即视为已强制下线。
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 0=活跃, 1=已登出, 2=被管理员吊销, 3=已过期
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class LoginCredentialLog(Base, AuditMixin):
    """凭据审计流水（登录成功/失败、登出、吊销），供安全审计与异常登录排查。"""

    __tablename__ = "t_login_credential_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, index=True)
    # 冗余用户名：用户被删除后仍要能看出是谁尝试登录。
    username: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    session_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 动作：login / logout / revoke 等。
    action: Mapped[str] = mapped_column(String(32), nullable=False, default="login")
    # 凭据类型：password / token 等。
    credential_type: Mapped[str] = mapped_column(String(32), nullable=False, default="password")
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    login_ip: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    user_agent: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # 失败原因或补充说明。
    message: Mapped[str] = mapped_column(String(256), nullable=False, default="")
