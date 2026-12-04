"""领域基础类型，供 API 层、服务层与仓储层共用。

之所以单独抽出这一层，是为了让"会话状态""工作流状态"这类跨层枚举只有一个
真相来源：接口返回、数据库写入、前端渲染都从这里取值，避免各层各自维护一份
魔数而逐渐漂移。
"""

from kf_agent.domain.conversation_status import ConversationStatus, label
from kf_agent.domain.workflow_status import WorkflowRunStatus

__all__ = ["ConversationStatus", "label", "WorkflowRunStatus"]
