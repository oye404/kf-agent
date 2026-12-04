"""订单与库存模型，支撑 ``query_order`` 与 ``query_inventory`` 两个工具。

这几张表是面向客服的"只读模型"：智能体可以查看订单的履约状态（例如"充值的赠品
没发货"）和 SKU 库存，但不需要、也不允许直接操作交易系统。数据由交易侧同步进来，
本平台只读不写业务字段，因此字段设计刻意精简——只保留回答客户问题所需的那部分。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class Order(Base, AuditMixin):
    """订单主表。

    ``order_no`` 是对客单号，客户口中说的就是它，因此全局唯一；``customer_phone``
    冗余存一份并建索引，因为大量咨询场景是"没登录、只报手机号"来查单。
    """

    __tablename__ = "t_order"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    customer_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    # 下单手机号，冗余存储以支持"凭手机号查单"。
    customer_phone: Mapped[str] = mapped_column(String(32), nullable=False, default="", index=True)
    # 订单状态：
    # pending（待支付）/ paid（已支付）/ shipped（已发货）/ completed（已完成）
    # / refunding（退款中）/ refunded（已退款）/ closed（已关闭）
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    # ISO 货币代码，默认人民币。
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="CNY")
    # 下单渠道（与接入渠道不是同一概念，这里是交易系统的销售渠道）。
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    remark: Mapped[str] = mapped_column(Text, nullable=False, default="")


class OrderItem(Base):
    """订单行项目。一个订单可有多个 SKU，逐行记录履约状态。"""

    __tablename__ = "t_order_item"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    unit_price: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    # 行级履约状态：pending（待发货）/ delivered（已发货）/ failed（发货失败）
    deliver_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")


class InventoryItem(Base):
    """SKU 库存。

    ``safety_stock`` 是补货警戒线：可用库存低于它时视为"紧张"，客服答复里需要
    提示补货周期，而不是简单回答"有货/无货"。
    """

    __tablename__ = "t_inventory_item"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    safety_stock: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warehouse: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 0=在售；非 0=停售。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
