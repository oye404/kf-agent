"""仓储层：数据访问的统一入口。

把 SQL 与 ORM 细节收在这一层，让上层服务与 API 只看到领域对象，
不必关心表结构、联表方式与分页写法。

这里重新导出消息仓储的常用函数，是为了让调用方写
``from kf_agent.repositories import create_message`` 即可，
不必记住它具体落在哪个子模块。
"""

from kf_agent.repositories.message_repo import (
    create_message,
    get_by_client_msg_id,
    list_messages,
    mark_read,
    message_to_dict,
    message_views,
)

__all__ = [
    "create_message",
    "get_by_client_msg_id",
    "list_messages",
    "mark_read",
    "message_to_dict",
    "message_views",
]
