"""会话状态码（唯一真相来源）。

历史上这里埋过一个真事故：Python 侧的镜像映射文档写的是
``1=pending, 2=in_progress, 3=ai_receiving``，而 agent-desk
（``internal/pkg/enums/im.go``）与 Web 客户端（``IMConversationStatus``）
实际约定的是::

    1 = AI接待中 (AI 服务中)
    2 = 待接入   (等待转人工接入)
    3 = 处理中   (人工处理中)
    4 = 已关闭   (已关闭)

其中有两项被弄反了，结果是坐席一旦"派单"，会话反而被标成"待接入"；
而每一条新建的 AI 会话都被写成了"处理中"。现在两侧都强制走本模块的常量，
不再允许在业务代码里直接写裸整数，防止同类错位再次发生。
"""

from __future__ import annotations

from typing import Final


class ConversationStatus:
    AI_SERVING: Final[int] = 1
    PENDING: Final[int] = 2
    ACTIVE: Final[int] = 3
    CLOSED: Final[int] = 4


#: 状态码到中文展示名的映射；未知码由 ``label`` 兜成空串，前端按空白处理。
LABELS: Final[dict[int, str]] = {
    ConversationStatus.AI_SERVING: "AI接待中",
    ConversationStatus.PENDING: "待接入",
    ConversationStatus.ACTIVE: "处理中",
    ConversationStatus.CLOSED: "已关闭",
}


def label(status: int | None) -> str:
    """把状态码翻成展示名。

    ``None`` 与未知码统一返回空串而非抛错：状态字段在历史数据里可能缺失，
    展示层不该因为一条脏数据整页报错。
    """
    return LABELS.get(int(status or 0), "")


__all__ = ["ConversationStatus", "LABELS", "label"]
