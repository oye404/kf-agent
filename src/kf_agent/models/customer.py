"""客户与公司模型。

``Customer`` 是"某个渠道上的一个访客/客户"，而不是登录用户：``user_id`` 只在客户
注册并绑定账号后才有值，未绑定时为 0。访客身份靠 ``external_id``（渠道侧的访客
UUID 或客服账号邮箱）认定，这是最容易踩坑的地方——早期用昵称匹配，把同名的不
相干访客合并成了同一个人。客户合并（去重）不删旧行，而是在旧行上写
``merged_into_id`` 指向主记录，历史引用因此继续可用。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class Company(Base, AuditMixin):
    """客户所属公司（B 端客户主体）。名称全局唯一，充当人工识别的主键。"""

    __tablename__ = "t_company"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 0=正常；非 0=停用。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Customer(Base, AuditMixin):
    """渠道上的一个客户（可能尚未注册账号）。"""

    __tablename__ = "t_customer"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 绑定的登录用户；0 表示未绑定（注意是 0 而不是 NULL）。
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    #: 渠道侧访客身份（访客 UUID / 客服账号邮箱）。
    #: 网页插件重连时会带上 ``X-External-Id``；早期按 ``name`` 匹配，结果把只是
    #: 恰好同名的无关访客合并成了一个人。
    external_id: Mapped[str] = mapped_column(String(128), nullable=False, default="", index=True)
    # 来源渠道；0 表示未知（历史数据）。
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # 性别编码，0 为默认值（未填写）。
    gender: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    company_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 主联系方式冗余在这里，列表页与按手机号检索都直接用它；完整联系方式在
    # ``t_customer_contact``。
    primary_mobile: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    primary_email: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: 客户合并后，别名行上的这一列指向主记录。
    #: 所有查询都会顺着它解析到主记录，因此旧的外部 ID 仍然能查到人。
    merged_into_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)


class CustomerContact(Base, AuditMixin):
    """客户的一种联系方式（手机 / 邮箱 / 其他）。

    后台把它当作客户表单里的列表来编辑，并通过
    ``/api/dashboard/customer-contact/list`` 读回；没有这张表时写入会被静默丢弃，
    面板永远显示"暂无联系方式"。
    """

    __tablename__ = "t_customer_contact"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # 联系方式类型：mobile / email / other。
    contact_type: Mapped[str] = mapped_column(String(16), nullable=False, default="mobile")
    contact_value: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # 是否主联系方式：每个客户最多一条，展示与通知优先使用它。
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 是否已核验（短信/邮件验证通过）。
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 来源标识（手工录入 / 导入 / 渠道同步），由写入方约定。
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
