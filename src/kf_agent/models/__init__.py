"""ORM 模型包：全平台业务表的统一登记处。

所有表都在这里被 import 一次，目的有二：

1. SQLAlchemy 的声明式基类靠"类被导入"才会把表注册进 ``Base.metadata``，
   建表/迁移脚本与测试里的 ``create_all`` 都依赖这一点；
2. ``__all__`` 是对外暴露的模型清单，仓库层与 API 层从这里取类型，不直接
   深入各子模块，便于后续拆分文件时保持引用稳定。

表按业务域分文件组织，跨表关系只用逻辑外键（普通 BIGINT 列）表达，数据库层
不建真实外键约束：迁移与分库时不必处理级联顺序，代价是引用完整性由应用层
（服务/仓库）保证。
"""

from kf_agent.models.agent import (
    AgentRevision,
    AgentRun,
    AgentStep,
    AgentToolCall,
    AIAgent,
    AIConfig,
    SkillDefinition,
)
from kf_agent.models.base import Base, TimestampMixin
from kf_agent.models.channel import Channel
from kf_agent.models.conversation import (
    Conversation,
    ConversationEventLog,
    ConversationInterrupt,
    ConversationParticipant,
    ConversationReadState,
)
from kf_agent.models.cron import CronJobRun
from kf_agent.models.customer import Company, Customer, CustomerContact
from kf_agent.models.intent import IntentLog
from kf_agent.models.knowledge import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeFaq,
    KnowledgeRetrieveLog,
)
from kf_agent.models.message import Message
from kf_agent.models.migration import DataMigrationState
from kf_agent.models.order import InventoryItem, Order, OrderItem
from kf_agent.models.organization import (
    AgentProfile,
    AgentTeam,
    AgentTeamSchedule,
)
from kf_agent.models.outbox import OutboxRecord
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket, TicketProgress
from kf_agent.models.user import Permission, Role, RolePermission, User, UserRole
from kf_agent.models.workflow import AIWorkflowNodeRun, AIWorkflowRun

__all__ = [
    "Base",
    "TimestampMixin",
    "User", "Role", "Permission", "UserRole", "RolePermission",
    "AgentProfile", "AgentTeam", "AgentTeamSchedule",
    "Customer", "Company", "CustomerContact",
    "Channel",
    "Conversation", "ConversationParticipant", "ConversationReadState",
    "ConversationEventLog", "ConversationInterrupt",
    "Message",
    "DataMigrationState",
    "AIAgent", "AgentRevision", "AgentRun", "AgentStep", "AgentToolCall", "AIConfig",
    "SkillDefinition",
    "KnowledgeBase", "KnowledgeDocument", "KnowledgeChunk", "KnowledgeFaq",
    "KnowledgeRetrieveLog",
    "Ticket", "TicketProgress",
    "IntentLog",
    "OutboxRecord",
    "CronJobRun",
    "Order", "OrderItem", "InventoryItem",
    "DashboardResource",
    "AIWorkflowRun", "AIWorkflowNodeRun",
]
