"""接入渠道模型。

一个渠道对应一个外部消息入口（网页插件、企业微信客服、Telegram……）。渠道既是
消息路由的第一跳，也是灰度发布的第二道闸门：最终的 AI 放量比例取"渠道比例"与
"智能体比例"的较小值，因此运营可以按渠道单独收缩。

``channel_id`` 是外部系统给的稳定标识（如企业微信的 open_kfid），全局唯一，
它才是消息回调时定位渠道的依据；``id`` 只是内部主键。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from kf_agent.models.base import AuditMixin, Base


class Channel(Base, AuditMixin):
    """一个外部接入渠道。"""

    __tablename__ = "t_channel"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # 渠道类型：web / wxwork_kf / telegram 等，决定用哪套收发适配器。
    channel_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 外部渠道标识，全局唯一；回调与去重都以它为准。
    channel_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    # 绑定的智能体；为空表示只做转人工、不启用 AI。
    ai_agent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 本渠道的 AI 灰度比例 0-100，与智能体比例取较小值后生效。
    ai_agent_rollout_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 上一版灰度比例，供一键回滚使用。
    previous_ai_agent_rollout_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 渠道专属配置 JSON（签名密钥、回调地址、欢迎语等），结构随 channel_type 而异。
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # 0=启用；非 0=停用，停用后不再接收新会话。
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
