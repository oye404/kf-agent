"""后台管理端的通用增删改查（CRUD）路由引擎（对齐 P-18）。

管理端约 35 个资源、近 200 个接口共享同一套动作：列表 / 全量列表 / 详情 /
新建 / 更新 / 删除 / 改状态 / 调排序。逐个手写只会制造重复，所以这里把「资源」
绑定到「仓储」，由 ``register_resource_routes`` 统一注册。

仓储分两类：

* **表仓储**：背后是真实的 SQLAlchemy 模型（客服坐席、客户、工单……）。
* **存储仓储**：数据落在 ``t_dashboard_resource`` 的 JSON 文档里，用于尚未
  迁表的资源。它同样是真持久化——过滤、排序、分页、更新都走数据库，
  不是进程内字典。

两类仓储都接收前端传来的驼峰（camelCase）请求体，并返回驼峰字段。字段名属于
接口契约，改名会直接打穿前端。

资源域：表仓储覆盖 user / role / permission、agent / ai-agent / ai-config、
customer / company、conversation / message、ticket / channel、knowledge-* 等；
存储仓储覆盖 tag、quick-reply、notification、ai-workflow、mcp、
asset、doc-page、session、support-community/* 等尚未建表的资源。

约定与边界：

* URL 形如 ``/api/dashboard/{resource}/{verb}``；``{resource}`` 用短横线命名
  （``ai-agent``、``knowledge-faq``），与 ``web/lib/api`` 里的路径一一对应。
* 鉴权不在本文件：``DashboardAuthMiddleware``（见 ``middleware/auth.py``）
  对整组 ``/api/dashboard`` 强制员工会话，并把主体写入 ``request.state.auth``。
  这里只取出 ``userId`` 作为审计字段。
* 错误统一用 ``JsonResult(success=False, errorCode=..., message=...)`` 表达，
  HTTP 状态码保持 200：前端只看 ``errorCode`` 决定是否跳登录页。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import InstrumentedAttribute

from kf_agent.infra.db import get_db
from kf_agent.models.agent import (
    AIAgent,
    AIConfig,
    SkillDefinition,
)
from kf_agent.models.channel import Channel
from kf_agent.models.conversation import Conversation
from kf_agent.models.customer import Company, Customer, CustomerContact
from kf_agent.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeFaq,
    KnowledgeRetrieveLog,
)
from kf_agent.models.message import Message
from kf_agent.models.organization import AgentProfile, AgentTeam
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket
from kf_agent.models.user import Permission, Role, User
from kf_agent.schemas.common import ErrorCode, JsonResult


# --------------------------------------------------------------------- 通用工具
def to_camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(p.title() for p in parts[1:])


def to_snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


#: 分页与排序参数。它们只控制查询形态，绝不能被当成列值拼进 WHERE，
#: 否则 ``page=2`` 会变成 ``page = 2`` 这种必然查不到的条件。
_CONTROL_PARAMS = frozenset(
    {
        "page",
        "limit",
        "size",
        "offset",
        "sort",
        "order",
        "orderBy",
        "orderField",
        "orderDir",
        "keyword",
        "q",
        "_",
        "_t",
    }
)

#: 自由文本字段用 ``LIKE`` 模糊匹配，其余列一律等值比较。
#: 这张白名单按前端表单语义挑选：名称类字段用户期望"包含"，而 id / 状态类
#: 必须精确，否则 ``status=1`` 会误命中 10、11。
_FUZZY_FIELDS = frozenset(
    {
        "name",
        "title",
        "question",
        "code",
        "username",
        "nickname",
        "phone",
        "email",
        "remark",
        "content",
        "description",
        "summary",
        "slug",
        "path",
    }
)

#: 前端把"不过滤"也编码成了字符串（下拉框的 "all"、空输入框的 ""），
#: 这些值必须等价于"没传该参数"，否则列表会被过滤成空。
_EMPTY_VALUES = frozenset({"", "all", "null", "undefined", "none"})


def _clean_filter(raw: Any) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip()
    return None if value.lower() in _EMPTY_VALUES else value


def _column_python_type(column: Any) -> Any:
    try:
        return column.type.python_type
    except (NotImplementedError, AttributeError):
        return str


def _condition(column: Any, raw: str, fuzzy: bool) -> Any:
    """把查询串里的原始文本转成 ``column`` 的一个 WHERE 条件。

    查询串永远是字符串，列却有 bool / int / float / 文本之分：先按列的 Python
    类型还原，再决定用 ``is_``、数值比较还是 ``ILIKE``。类型转换失败返回
    ``None``，由调用方跳过——坏参数不应该让整个列表 500。
    """
    py_type = _column_python_type(column)
    if py_type is bool:
        return column.is_(raw.lower() in {"1", "true", "yes", "on"})
    if py_type in (int, float):
        try:
            return column == py_type(raw)
        except (TypeError, ValueError):
            return None
    if fuzzy:
        return column.ilike(f"%{raw}%")
    return column == raw


def _apply_query_filters(
    stmt: Any, model: Any, request: Request, *, skip: frozenset[str] = frozenset()
) -> Any:
    """把查询串里所有能映射到模型列的参数拼进 WHERE。

    管理端页面直接拿表单状态调 ``toQueryString``（``aiAgentId``、``teamId``、
    ``modelType``、``code``……），参数名是驼峰、列名是蛇形。没有这层通用映射，
    前端传的筛选条件会被静默忽略，列表永远返回全量。
    """
    for key, raw in request.query_params.multi_items():
        if key in _CONTROL_PARAMS or key in skip:
            continue
        value = _clean_filter(raw)
        if value is None:
            continue
        column = getattr(model, to_snake(key), None)
        if not isinstance(column, InstrumentedAttribute):
            continue
        condition = _condition(column, value, key in _FUZZY_FIELDS)
        if condition is not None:
            stmt = stmt.where(condition)
    return stmt


def _body_condition(column: Any, raw: Any, fuzzy: bool) -> Any:
    """把 POST 请求体里的值转成 WHERE 条件（标量用比较，数组用 ``IN``）。

    数组形态对应前端的"多选筛选"：空数组与全空值应当视为不过滤，
    而不是拼出 ``IN ()`` 这种恒假条件。
    """
    if isinstance(raw, dict):
        return None
    if isinstance(raw, list | tuple | set):
        values = [value for value in (_clean_filter(item) for item in raw) if value is not None]
        if not values:
            return None
        py_type = _column_python_type(column)
        if py_type is bool:
            return column.in_([value.lower() in {"1", "true", "yes", "on"} for value in values])
        if py_type in (int, float):
            cast_values = []
            for value in values:
                try:
                    cast_values.append(py_type(value))
                except (TypeError, ValueError):
                    continue
            return column.in_(cast_values) if cast_values else None
        return column.in_(values)
    value = _clean_filter(raw)
    return None if value is None else _condition(column, value, fuzzy)


def _apply_body_filters(stmt: Any, model: Any, body: Mapping[str, Any]) -> Any:
    """把 POST ``/list`` 的请求体也当作列过滤条件。

    agent-desk 把列表请求体绑定成过滤结构；本实现主要读查询串，若不处理请求体，
    ``{"datasetId": 3}`` 这类提交会静默变成"列出全部行"。
    """
    for key, raw in body.items():
        if key in _CONTROL_PARAMS:
            continue
        column = getattr(model, to_snake(key), None)
        if not isinstance(column, InstrumentedAttribute):
            continue
        condition = _body_condition(column, raw, key in _FUZZY_FIELDS)
        if condition is not None:
            stmt = stmt.where(condition)
    return stmt


def _apply_keyword(stmt: Any, model: Any, request: Request, body: Mapping[str, Any] | None = None) -> Any:
    """关键词在全部模糊字段上做 OR 匹配。

    列表页顶部的搜索框不指定字段，语义是"任意文本列包含"；逐个字段 OR 起来，
    再用 ``coalesce`` 之外的普通条件组合即可。
    """
    keyword = _clean_filter(request.query_params.get("keyword") or request.query_params.get("q"))
    if keyword is None and body:
        keyword = _clean_filter(body.get("keyword") or body.get("q"))
    if keyword is None:
        return stmt
    clauses = [
        getattr(model, field).ilike(f"%{keyword}%")
        for field in _FUZZY_FIELDS
        if isinstance(getattr(model, field, None), InstrumentedAttribute)
    ]
    return stmt.where(or_(*clauses)) if clauses else stmt


def _principal(request: Request) -> dict[str, Any]:
    principal = getattr(request.state, "auth", None)
    return principal if isinstance(principal, dict) else {}


def _principal_id(request: Request) -> int | None:
    value = _principal(request).get("userId")
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


async def enrich_audit_names(session: AsyncSession, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """用存下来的用户 id 反查 ``createUserName`` / ``updateUserName``。

    agent-desk 在每行审计字段里冗余存了姓名；这里只存 id，所以列表返回前必须
    一次性批量解析。不解析的话"创建人"列整列空白，逐行查库又会退化成 N+1。
    """
    if not items:
        return items
    ids: set[int] = set()
    for item in items:
        for key in ("createUserId", "updateUserId", "createdBy"):
            try:
                value = int(item.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if value:
                ids.add(value)
    names: dict[int, str] = {}
    if ids:
        rows = (
            await session.execute(
                select(User.id, User.nickname, User.username).where(User.id.in_(ids))
            )
        ).all()
        names = {row[0]: (row[1] or row[2] or "") for row in rows}
    for item in items:
        for id_key, name_key in (
            ("createUserId", "createUserName"),
            ("updateUserId", "updateUserName"),
        ):
            if id_key not in item:
                continue
            try:
                user_id = int(item.get(id_key) or 0)
            except (TypeError, ValueError):
                user_id = 0
            item[name_key] = names.get(user_id, "")
    return items


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore")
    return value


def model_to_dict(obj: Any) -> dict[str, Any]:
    """把 SQLAlchemy 模型序列化成前端要的驼峰字典。

    日期转 ISO 字符串、字节按 UTF-8 解码；其余值交给 FastAPI 的 JSON 编码器。
    字段名转换是接口契约，不只是风格问题。
    """
    result: dict[str, Any] = {}
    for col in obj.__table__.columns:
        result[to_camel(col.name)] = _jsonable(getattr(obj, col.name, None))
    return result


def store_to_dict(row: DashboardResource) -> dict[str, Any]:
    """把 JSON 文档与公共索引列合并成一个视图。

    存储仓储的文档里可能没有 id / 状态 / 时间（旧数据尤其如此），这里用真实列
    兜底，并同时给出 ``createTime`` / ``createdAt`` 两种拼写以兼容不同页面。
    """
    try:
        payload = json.loads(row.payload or "{}")
    except json.JSONDecodeError:
        payload = {}
    data = dict(payload)
    data.update(
        {
            "id": row.id,
            "name": data.get("name") or row.name,
            "status": row.status,
            "statusCode": row.status,
            "sortNo": row.sort_no,
            "createUserId": row.create_user_id,
            "createdBy": row.create_user_id,
            "createTime": row.created_at.isoformat() if row.created_at else None,
            "createdAt": row.created_at.isoformat() if row.created_at else None,
            "updateTime": row.updated_at.isoformat() if row.updated_at else None,
            "updatedAt": row.updated_at.isoformat() if row.updated_at else None,
        }
    )
    return data


def _empty_page() -> dict:
    return {"results": [], "page": {"page": 1, "limit": 20, "total": 0}}


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


def _page_number(raw: Any, default: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _page_meta(request: Request, total: int, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    page = _page_number(request.query_params.get("page") or body.get("page"), 1)
    limit = _page_number(
        request.query_params.get("limit") or body.get("limit") or body.get("size"), 20
    )
    return {"page": page, "limit": limit, "total": total}


# --------------------------------------------------------- 资源映射
# 有真实数据表的资源（路由键 -> 模型）
RESOURCE_MODELS: dict[str, Any] = {
    "agent": AgentProfile,
    "agent-team": AgentTeam,
    "ai-agent": AIAgent,
    "ai-config": AIConfig,
    "channel": Channel,
    "company": Company,
    "conversation": Conversation,
    "customer": Customer,
    "customer-contact": CustomerContact,
    "knowledge-base": KnowledgeBase,
    "knowledge-faq": KnowledgeFaq,
    "knowledge-document": KnowledgeDocument,
    "knowledge-retrieve-log": KnowledgeRetrieveLog,
    "message": Message,
    "permission": Permission,
    "role": Role,
    "skill-definition": SkillDefinition,
    "ticket": Ticket,
    "user": User,
}

#: 凭据列：既不能回显，也不能被编辑表单里的空值覆盖。
#: 打开编辑弹窗时 ``apiKey`` 是故意留空的（前端拿不到明文），若按普通字段
#: "空值即写入"处理，一次无关的保存就会把已存的密钥清掉。
SECRET_COLUMNS: dict[str, tuple[str, ...]] = {
    "ai-config": ("api_key",),
}


async def _decorate_ai_config(session: AsyncSession, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把原始密钥换成 ``hasApiKey`` 布尔标记，只暴露"是否已配置"。"""
    for item in items:
        secret = item.pop("apiKey", None)
        item["hasApiKey"] = bool(secret)
        item.setdefault("remark", "")
    return items


async def _decorate_company(session: AsyncSession, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """补上 ``customerCount``：公司列表要显示名下账号数，单条公司行无从得知。"""
    ids = [int(item["id"]) for item in items if item.get("id")]
    counts: dict[int, int] = {}
    if ids:
        rows = (
            await session.execute(
                select(Customer.company_id, func.count())
                .where(Customer.company_id.in_(ids))
                .group_by(Customer.company_id)
            )
        ).all()
        counts = {int(cid): int(total) for cid, total in rows if cid}
    for item in items:
        item["customerCount"] = counts.get(int(item.get("id") or 0), 0)
    return items


async def _decorate_agent_profile(
    session: AsyncSession, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """把坐席与其登录账号、团队名连接起来。

    ``AdminAgentProfile`` 表格渲染 ``username`` / ``nickname`` / ``teamName``；
    不做这个连接，坐席列表每行的姓名都是空白。
    """
    user_ids = {int(item.get("userId") or 0) for item in items} - {0}
    users: dict[int, tuple[str, str]] = {}
    if user_ids:
        rows = (
            await session.execute(
                select(User.id, User.username, User.nickname).where(User.id.in_(user_ids))
            )
        ).all()
        users = {uid: (uname or "", nick or "") for uid, uname, nick in rows}

    team_ids = {int(item.get("teamId") or 0) for item in items} - {0}
    team_names: dict[int, str] = {}
    if team_ids:
        rows = (
            await session.execute(
                select(AgentTeam.id, AgentTeam.name).where(AgentTeam.id.in_(team_ids))
            )
        ).all()
        team_names = {int(tid): name for tid, name in rows}

    for item in items:
        username, nickname = users.get(int(item.get("userId") or 0), ("", ""))
        item["username"] = username
        item["nickname"] = nickname
        item["teamName"] = team_names.get(int(item.get("teamId") or 0), "")
        if not item.get("displayName"):
            item["displayName"] = nickname or username
    return items


TABLE_DECORATORS: dict[str, Any] = {
    "agent": _decorate_agent_profile,
    "ai-config": _decorate_ai_config,
    "company": _decorate_company,
}

#: 只在单行读取时应用：列表页保持廉价，不为一页数据拉全部明细。
DETAIL_DECORATORS: dict[str, Any] = {
}

# 存储仓储资源（路由键 -> 存储里的 resource 名），用于尚未建表的资源
STORE_RESOURCES: dict[str, str] = {
    "ai-workflow": "ai-workflow",
    "asset": "asset",
    "knowledge-directory": "knowledge-directory",
    "mcp": "mcp",
    "notification": "notification",
    "quick-reply": "quick-reply",
    "session": "session",
    "tag": "tag",
}


async def _fresh(session: AsyncSession, obj: Any) -> Any:
    """序列化前重新加载服务端默认值 / onupdate 列。

    在 await 之外访问已过期属性，异步 SQLAlchemy 会抛 MissingGreenlet；
    所以在仍处于 greenlet 上下文时主动 refresh。
    """
    try:
        await session.refresh(obj)
    except Exception:  # noqa: BLE001 - 已删除的行无法 refresh
        pass
    return obj


# ------------------------------------------------------------------ 处理器工厂
async def _decorate_agent_team(
    session: AsyncSession, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """补上团队负责人姓名与成员数。

    成员关系以 ``AgentProfile.team_id`` 为准（一个坐席只属于一个团队），
    所以人数是普通 SQL 聚合，而不是 JSON 里的 ``memberIds`` 数组。
    """
    leader_ids = {int(item.get("leaderUserId") or 0) for item in items} - {0}
    leaders: dict[int, tuple[str, str]] = {}
    if leader_ids:
        rows = (
            await session.execute(
                select(User.id, User.username, User.nickname).where(User.id.in_(leader_ids))
            )
        ).all()
        leaders = {uid: (uname or "", nick or "") for uid, uname, nick in rows}

    team_ids = {int(item["id"]) for item in items if item.get("id")}
    counts: dict[int, int] = {}
    if team_ids:
        rows = (
            await session.execute(
                select(AgentProfile.team_id, func.count())
                .where(AgentProfile.team_id.in_(team_ids))
                .group_by(AgentProfile.team_id)
            )
        ).all()
        counts = {int(tid): int(total) for tid, total in rows}
    for item in items:
        username, nickname = leaders.get(int(item.get("leaderUserId") or 0), ("", ""))
        item["leaderUsername"] = username
        item["leaderNickname"] = nickname
        item["memberCount"] = counts.get(int(item.get("id") or 0), 0)
    return items


def _json_array(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


async def _decorate_skill_definition(
    session: AsyncSession, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """表里把示例与工具白名单存成 JSON 文本，编辑器需要的是数组。"""
    for item in items:
        item["examples"] = _json_array(item.get("examples"))
        item["toolWhitelist"] = _json_array(item.get("toolWhitelist"))
        item["description"] = item.get("description") or ""
        item["instruction"] = item.get("instruction") or ""
    return items


async def _decorate_knowledge_faq(
    session: AsyncSession, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """列表需要 ``similarQuestions`` 数组，以及知识库名和状态中文名。"""
    kb_ids = {int(item.get("knowledgeBaseId") or 0) for item in items} - {0}
    names: dict[int, str] = {}
    if kb_ids:
        names = {
            int(kid): str(name or "")
            for kid, name in (
                await session.execute(
                    select(KnowledgeBase.id, KnowledgeBase.name).where(
                        KnowledgeBase.id.in_(kb_ids)
                    )
                )
            ).all()
        }
    status_names = {0: "启用", 1: "停用"}
    index_names = {"pending": "待索引", "indexed": "已索引", "failed": "索引失败"}
    for item in items:
        item["similarQuestions"] = _json_array(item.get("similarQuestions"))
        item["knowledgeBaseName"] = names.get(int(item.get("knowledgeBaseId") or 0), "")
        item["statusName"] = status_names.get(int(item.get("status") or 0), "")
        item["indexStatusName"] = index_names.get(
            str(item.get("indexStatus") or ""), str(item.get("indexStatus") or "")
        )
        item.setdefault("hitCount", 0)
        item.setdefault("remark", "")
    return items


async def _decorate_ai_workflow(
    session: AsyncSession, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """把存储文档映射成 ``AIWorkflow``。

    工作台画布读 ``item.draftDefinition``，发布徽标看 ``item.publishedVersionId``；
    文档里存的却是 ``definition`` 和一个裸版本号，两者在客户端都是 undefined
    （空白画布、"草稿"徽标常驻、智能体绑定下拉为空）。
    """
    for item in items:
        # ``definition`` 是可编辑草稿，画布读的字段名是 ``draftDefinition``。
        # 这里派生而不是另存一份，避免 update 后留下过期快照。
        definition = item.get("definition") or {}
        item["draftDefinition"] = definition if isinstance(definition, dict) else {}
        item["description"] = item.get("description") or ""
        try:
            item["publishedVersionId"] = int(item.get("publishedVersionId") or 0)
        except (TypeError, ValueError):
            item["publishedVersionId"] = 0
        item.setdefault("sortNo", 0)
    return items


STORE_DECORATORS: dict[str, Any] = {
    "ai-workflow": _decorate_ai_workflow,
}

# 团队已从 JSON 存储迁到真实表（P1-4）。它的装饰器定义在表装饰器
# 映射之后，所以只能在这里补注册——这是定义顺序决定的。
TABLE_DECORATORS["agent-team"] = _decorate_agent_team
TABLE_DECORATORS["skill-definition"] = _decorate_skill_definition
TABLE_DECORATORS["knowledge-faq"] = _decorate_knowledge_faq


# ------------------------------------------------------------ 写入适配器
#: ``资源 -> (data, body, creating) -> data``：补齐创建表单无法知道的服务端列
#: （如 ``ticket_no``），或在写入列之前把前端枚举词汇规范化。
RESOURCE_PREPARERS: dict[str, Any] = {}

#: ``资源 -> async (session, obj, prepared)``：在 update 真正写列之前执行。
#: 需要保留编辑历史的资源在这里给当前行拍快照，也可以丢弃客户端不该拥有的字段。
RESOURCE_BEFORE_WRITE: dict[str, Any] = {}

#: ``资源 -> async (session, obj, body)``：表单会编辑、但不在本行上的副表数据
#: （例如工单标签）。
RESOURCE_AFTER_WRITE: dict[str, Any] = {}

TICKET_STATUSES = frozenset({"pending", "in_progress", "done"})
TICKET_STATUS_ALIASES = {
    "processing": "in_progress",
    "in-progress": "in_progress",
    "doing": "in_progress",
    "resolved": "done",
    "closed": "done",
    "completed": "done",
}
TICKET_SOURCE_ALIASES = {"ai": "conversation", "im": "conversation", "web": "manual"}


def normalize_ticket_status(raw: Any) -> str:
    value = str(raw or "").strip().lower()
    value = TICKET_STATUS_ALIASES.get(value, value)
    return value if value in TICKET_STATUSES else "pending"


def _prepare_ticket(data: dict[str, Any], body: dict[str, Any], creating: bool) -> dict[str, Any]:
    """``CreateTicketPayload`` 里没有 ``ticketNo``，由服务端生成。

    ``t_ticket.ticket_no`` 是 NOT NULL，此前从界面新建工单会以 NotNullViolation
    失败，再被通用处理器包成 100001。
    """
    import uuid

    from kf_agent.models.ticket import Ticket  # noqa: F401  （用于列自省）

    if creating and not data.get("ticket_no"):
        data["ticket_no"] = f"T{datetime.now():%Y%m%d}{uuid.uuid4().hex[:4].upper()}"
    if "status" in data or creating:
        data["status"] = normalize_ticket_status(data.get("status") or "pending")
    if "source" in data:
        raw = str(data["source"] or "").strip()
        data["source"] = TICKET_SOURCE_ALIASES.get(raw, raw or "manual")
    data.setdefault("channel", "") if creating else None
    return data


async def _after_write_ticket(session: AsyncSession, obj: Any, body: dict[str, Any]) -> None:
    """持久化 ``tagIds``：标签随表单编辑，但数据放在旁的存储文档里。"""
    if "tagIds" not in body and "tagIds" not in {to_snake(k) for k in body}:
        return
    raw = body.get("tagIds")
    if not isinstance(raw, list):
        return
    tag_ids = [int(x) for x in raw if str(x).isdigit()]
    row = (
        await session.execute(
            select(DashboardResource).where(
                DashboardResource.resource == "ticket-tag",
                DashboardResource.name == f"ticket-{obj.id}",
            )
        )
    ).scalars().first()
    payload = {"ticketId": obj.id, "tagIds": tag_ids}
    if row is None:
        session.add(
            DashboardResource(
                resource="ticket-tag",
                name=f"ticket-{obj.id}",
                status=0,
                payload=json.dumps(payload, ensure_ascii=False),
            )
        )
    else:
        row.payload = json.dumps(payload, ensure_ascii=False)
    await session.flush()


RESOURCE_PREPARERS["ticket"] = _prepare_ticket
RESOURCE_AFTER_WRITE["ticket"] = _after_write_ticket


def _prepare_skill_definition(
    data: dict[str, Any], body: dict[str, Any], creating: bool
) -> dict[str, Any]:
    """编辑器发数组，列却是 JSON 文本。

    没有这层适配时，创建/更新会把 ``list`` 塞进 ``Text`` 列（asyncpg 直接拒绝），
    之后读取又把字符串交给期望 ``string[]`` 的界面。
    """
    if creating:
        if not str(data.get("name") or "").strip():
            raise ValueError("name is required")
        if not str(data.get("instruction") or "").strip():
            raise ValueError("instruction is required")
    for column in ("examples", "tool_whitelist", "versions"):
        if column not in data:
            continue
        value = data.get(column)
        if value is None:
            data[column] = "[]"
        elif isinstance(value, list):
            data[column] = json.dumps(
                [str(entry).strip() for entry in value if str(entry).strip()],
                ensure_ascii=False,
            )
    return data


RESOURCE_PREPARERS["skill-definition"] = _prepare_skill_definition


#: 一个技能保留多少份编辑快照。恢复按钮只需要最近一份，历史直接存行内，
#: 不另建副表。
SKILL_VERSION_LIMIT = 20


async def _snapshot_skill_version(
    session: AsyncSession, obj: SkillDefinition, prepared: dict[str, Any]
) -> None:
    """记录编辑前状态，供 ``/restore`` 回滚。

    旧实现在更新处理器里追加版本；通用表 CRUD 没有这一步，"恢复"因此长期失败。
    ``versions`` 是服务端拥有的历史，客户端传来的值会被丢弃。
    """
    prepared.pop("versions", None)
    try:
        versions = json.loads(obj.versions or "[]")
    except (TypeError, ValueError):
        versions = []
    if not isinstance(versions, list):
        versions = []
    versions = [v for v in versions if isinstance(v, dict)]
    next_version = max((int(v.get("version") or 0) for v in versions), default=0) + 1
    versions.append(
        {
            "version": next_version,
            "snapshot": {
                "name": obj.name,
                "code": obj.code,
                "description": obj.description,
                "instruction": obj.instruction,
                "remark": obj.remark,
                "examples": _json_array(obj.examples),
                "toolWhitelist": _json_array(obj.tool_whitelist),
            },
            "updatedAt": datetime.now(UTC).isoformat(),
        }
    )
    obj.versions = json.dumps(versions[-SKILL_VERSION_LIMIT:], ensure_ascii=False)


RESOURCE_BEFORE_WRITE["skill-definition"] = _snapshot_skill_version


# ------------------------------------------------------------ FAQ（P2-6）
def _prepare_knowledge_faq(
    data: dict[str, Any], body: dict[str, Any], creating: bool
) -> dict[str, Any]:
    if creating:
        for column, label in (("question", "question"), ("answer", "answer")):
            if not str(data.get(column) or "").strip():
                raise ValueError(f"{label} is required")
    if "similar_questions" in data:
        value = data.get("similar_questions")
        if value is None:
            data["similar_questions"] = "[]"
        elif isinstance(value, list):
            data["similar_questions"] = json.dumps(
                [str(x).strip() for x in value if str(x).strip()], ensure_ascii=False
            )
        elif not isinstance(value, str):
            data["similar_questions"] = json.dumps(list(value), ensure_ascii=False)
    if data.get("directory_id") in ("", None):
        data["directory_id"] = None
    return data


RESOURCE_PREPARERS["knowledge-faq"] = _prepare_knowledge_faq


async def _after_knowledge_faq_write(
    session: AsyncSession, obj: Any, body: dict[str, Any]
) -> None:
    """让检索分块与 FAQ 问答对保持一致（增改时重建对应 chunk）。"""
    from kf_agent.knowledge.faq import sync_faq_chunk

    await sync_faq_chunk(session, obj)


RESOURCE_AFTER_WRITE["knowledge-faq"] = _after_knowledge_faq_write


async def _before_knowledge_faq_delete(session: AsyncSession, obj: Any) -> None:
    from kf_agent.knowledge.faq import delete_faq_chunk

    await delete_faq_chunk(session, int(obj.id))


RESOURCE_BEFORE_DELETE: dict[str, Any] = {"knowledge-faq": _before_knowledge_faq_delete}


#: ``资源 -> async (session, obj)``：状态变更后重建派生数据（如启停 FAQ 的索引）。
async def _after_knowledge_faq_status(session: AsyncSession, obj: Any) -> None:
    from kf_agent.knowledge.faq import sync_faq_chunk

    await sync_faq_chunk(session, obj)


RESOURCE_AFTER_STATUS: dict[str, Any] = {
    "knowledge-faq": _after_knowledge_faq_status,
}


def _table_handlers(model: Any, resource: str = ""):
    """为一个真实表生成 9 个标准动作的处理器。

    所有动作共享同一条流水线：取请求体 → 拼过滤 → 分页/排序 → 序列化 →
    解析审计姓名 → 资源装饰器。差异点（服务端列、密钥、副表写入）通过
    ``RESOURCE_*`` 钩子注入，而不是在这里按资源名写分支。
    """
    async def _finish(session: AsyncSession, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items = await enrich_audit_names(session, items)
        decorator = TABLE_DECORATORS.get(resource)
        if decorator is not None:
            items = await decorator(session, items)
        return items

    async def list_items(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        page = _page_number(request.query_params.get("page") or body.get("page"), 1)
        limit = _page_number(
            request.query_params.get("limit") or body.get("limit") or body.get("size"), 20
        )
        stmt = select(model)
        stmt = _apply_query_filters(stmt, model, request)
        stmt = _apply_body_filters(stmt, model, body)
        stmt = _apply_keyword(stmt, model, request, body)
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await session.execute(count_stmt)).scalar() or 0
        rows = (
            (
                await session.execute(
                    stmt.order_by(
                        model.sort_no.asc() if hasattr(model, "sort_no") else model.id.desc()
                    )
                    .offset((page - 1) * limit)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        results = await _finish(session, [model_to_dict(r) for r in rows])
        return JsonResult(
            data={"results": results, "page": _page_meta(request, total, body)}
        )

    async def get_item(item_id: int, session: AsyncSession = Depends(get_db)) -> JsonResult:
        obj = await session.get(model, item_id)
        if not obj:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        payload = await _finish(session, [model_to_dict(obj)])
        detail = DETAIL_DECORATORS.get(resource)
        if detail is not None:
            payload = await detail(session, payload)
        return JsonResult(data=payload[0])

    async def create_item(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        data = {to_snake(k): v for k, v in body.items()}
        data = {k: v for k, v in data.items() if hasattr(model, k) and k != "id"}
        # 新建时凭据为空就当没传，避免写一个空密钥进库。
        for column in SECRET_COLUMNS.get(resource, ()):
            if not data.get(column):
                data.pop(column, None)
        if "create_user_id" in model.__table__.columns:
            data["create_user_id"] = data.get("create_user_id") or _principal_id(request)
        preparer = RESOURCE_PREPARERS.get(resource)
        try:
            if preparer is not None:
                data = preparer(data, body, True)
            obj = model(**data)
            session.add(obj)
            await session.flush()
            await _fresh(session, obj)
            after_write = RESOURCE_AFTER_WRITE.get(resource)
            if after_write is not None:
                await after_write(session, obj, body)
            payload = await _finish(session, [model_to_dict(obj)])
            return JsonResult(data=payload[0])
        except Exception as exc:  # noqa: BLE001
            return JsonResult(
                success=False, errorCode=ErrorCode.INVALID_PARAM, message=str(exc)[:200]
            )

    async def update_item(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        item_id = body.get("id") or request.query_params.get("id")
        if not item_id:
            return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="id required")
        obj = await session.get(model, int(item_id))
        if not obj:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        secrets = set(SECRET_COLUMNS.get(resource, ()))
        prepared = {
            to_snake(key): value
            for key, value in body.items()
            if to_snake(key) != "id" and hasattr(obj, to_snake(key))
        }
        preparer = RESOURCE_PREPARERS.get(resource)
        try:
            if preparer is not None:
                prepared = preparer(prepared, body, False)
        except Exception as exc:  # noqa: BLE001 - 表单值非法
            return JsonResult(
                success=False, errorCode=ErrorCode.INVALID_PARAM, message=str(exc)[:200]
            )
        before_write = RESOURCE_BEFORE_WRITE.get(resource)
        if before_write is not None:
            await before_write(session, obj, prepared)
        for column, value in prepared.items():
            if column in secrets and not value:
                # 编辑表单里的空密钥表示"保持原值不变"。
                continue
            setattr(obj, column, value)
        if "update_user_id" in model.__table__.columns:
            obj.update_user_id = _principal_id(request)
        await session.flush()
        await _fresh(session, obj)
        after_write = RESOURCE_AFTER_WRITE.get(resource)
        if after_write is not None:
            await after_write(session, obj, body)
        payload = await _finish(session, [model_to_dict(obj)])
        return JsonResult(data=payload[0])

    async def delete_item(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        item_id = body.get("id") or request.query_params.get("id")
        if not item_id:
            return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="id required")
        obj = await session.get(model, int(item_id))
        if not obj:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        before_delete = RESOURCE_BEFORE_DELETE.get(resource)
        if before_delete is not None:
            await before_delete(session, obj)
        await session.delete(obj)
        await session.flush()
        return JsonResult(data={"id": int(item_id), "deleted": True})

    async def update_status(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        item_id = body.get("id")
        status = body.get("status", body.get("statusCode"))
        if not item_id or status is None:
            return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="id/status required")
        obj = await session.get(model, int(item_id))
        if not obj:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        if hasattr(obj, "status"):
            obj.status = status if isinstance(status, str) else int(status)
        if "update_user_id" in model.__table__.columns:
            obj.update_user_id = _principal_id(request)
        after_status = RESOURCE_AFTER_STATUS.get(resource)
        if after_status is not None:
            await after_status(session, obj)
        await session.flush()
        await _fresh(session, obj)
        payload = await _finish(session, [model_to_dict(obj)])
        return JsonResult(data=payload[0])

    async def update_sort(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        items = body.get("items") or ([body] if body.get("id") else [])
        updated = 0
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            obj = await session.get(model, int(item["id"]))
            if obj is not None and hasattr(obj, "sort_no"):
                obj.sort_no = int(item.get("sortNo", item.get("sort_no", 0)) or 0)
                updated += 1
        await session.flush()
        return JsonResult(data={"updated": updated})

    async def list_all(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        stmt = select(model)
        stmt = _apply_query_filters(stmt, model, request)
        stmt = _apply_body_filters(stmt, model, body)
        stmt = _apply_keyword(stmt, model, request, body)
        if hasattr(model, "sort_no"):
            stmt = stmt.order_by(model.sort_no.asc())
        # 下拉框用的全量列表，硬上限 500，防止误把大表整体拖出来。
        rows = (await session.execute(stmt.limit(500))).scalars().all()
        results = await _finish(session, [model_to_dict(r) for r in rows])
        return JsonResult(data=results)

    async def batch_delete(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        ids = [int(x) for x in (body.get("ids") or []) if str(x).isdigit()]
        deleted = 0
        for item_id in ids:
            obj = await session.get(model, item_id)
            if obj is not None:
                await session.delete(obj)
                deleted += 1
        await session.flush()
        return JsonResult(data={"deleted": deleted})

    return {
        "list": list_items,
        "get": get_item,
        "create": create_item,
        "update": update_item,
        "delete": delete_item,
        "update_status": update_status,
        "update_sort": update_sort,
        "list_all": list_all,
        "batch_delete": batch_delete,
    }


#: 这些键虽然出现在请求体里，却落在真实列而非 JSON 文档中，过滤时要走列条件。
_STORE_META_KEYS = frozenset(
    {
        "name",
        "status",
        "status_code",
        "statusCode",
        "sort_no",
        "sortNo",
        "create_user_id",
        "createUserId",
        "created_by",
        "createdBy",
    }
)


def _payload_field(key: str) -> Any:
    # payload 是文本列，``->>`` 需要 jsonb 操作数，所以先 cast。
    return cast(DashboardResource.payload, JSONB).op("->>")(key)


def _payload_condition(expression: Any, raw: str, fuzzy: bool) -> Any:
    conditions = []
    if fuzzy:
        conditions.append(expression.ilike(f"%{raw}%"))
    # ``->>`` 取出的是文本，按文本比较可避免类型转换错误。
    conditions.append(expression == raw)
    return or_(*conditions)


def _store_column_filters(stmt: Any, request: Request) -> Any:
    """命中 ``t_dashboard_resource`` 索引列的过滤（name / status）。"""
    name = _clean_filter(
        request.query_params.get("name")
        or request.query_params.get("title")
        or request.query_params.get("keyword")
    )
    if name is not None:
        stmt = stmt.where(DashboardResource.name.ilike(f"%{name}%"))
    status = _clean_filter(
        request.query_params.get("status") or request.query_params.get("statusCode")
    )
    if status is not None:
        try:
            stmt = stmt.where(DashboardResource.status == int(status))
        except ValueError:
            pass
    return stmt


def _store_payload_filters(session: AsyncSession, stmt: Any, request: Request) -> Any:
    """落在 JSON 文档内部的过滤（``title``、``groupName``……）。

    存储仓储没有真实列可查，只能在 JSON 文档里取字段比较（``->>``）。
    键同时尝试驼峰与蛇形，因为历史数据两种写法都有。
    """
    for key, raw in request.query_params.multi_items():
        if key in _CONTROL_PARAMS:
            continue
        value = _clean_filter(raw)
        if value is None:
            continue
        snake = to_snake(key)
        if snake in _STORE_META_KEYS or key in _STORE_META_KEYS or key == "title":
            # name/status/sort 在真实列上；``title`` 同时充当显示名，
            # 已由上面的列过滤处理，这里跳过以免条件重复。
            continue
        fuzzy = key in _FUZZY_FIELDS or snake in _FUZZY_FIELDS
        candidates = [
            _payload_condition(_payload_field(name), value, fuzzy)
            for name in {key, snake}
        ]
        stmt = stmt.where(or_(*candidates))
    return stmt


def _store_handlers(resource: str):
    """为一个 JSON 存储资源生成标准动作。

    文档与元数据分离：``name``/``status``/``sort_no`` 是
    真实列（可索引、可排序），其余字段整体进 ``payload``。更新采用"读旧文档 →
    合并 → 写回"，所以局部提交不会抹掉未提交的字段。
    """
    async def _finish(session: AsyncSession, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items = await enrich_audit_names(session, items)
        decorator = STORE_DECORATORS.get(resource)
        if decorator is not None:
            items = await decorator(session, items)
        return items

    async def _rows(request: Request, session: AsyncSession = Depends(get_db)):
        page = int(request.query_params.get("page", 1) or 1)
        limit = int(request.query_params.get("limit", 20) or 20)
        stmt = select(DashboardResource).where(DashboardResource.resource == resource)
        stmt = _store_column_filters(stmt, request)
        stmt = _store_payload_filters(session, stmt, request)
        total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
        rows = (
            (
                await session.execute(
                    stmt.order_by(DashboardResource.sort_no.asc(), DashboardResource.id.desc())
                    .offset((page - 1) * limit)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return rows, total

    async def list_items(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        rows, total = await _rows(request, session)
        results = await _finish(session, [store_to_dict(r) for r in rows])
        return JsonResult(data={"results": results, "page": _page_meta(request, total)})

    async def list_all(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        stmt = select(DashboardResource).where(DashboardResource.resource == resource)
        stmt = _store_column_filters(stmt, request)
        stmt = _store_payload_filters(session, stmt, request)
        rows = (
            (await session.execute(stmt.order_by(DashboardResource.sort_no.asc()).limit(500)))
            .scalars()
            .all()
        )
        results = await _finish(session, [store_to_dict(r) for r in rows])
        return JsonResult(data=results)

    async def get_item(item_id: int, session: AsyncSession = Depends(get_db)) -> JsonResult:
        row = await session.get(DashboardResource, item_id)
        if not row or row.resource != resource:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        payload = await _finish(session, [store_to_dict(row)])
        return JsonResult(data=payload[0])

    def _split_payload(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """把请求体拆成 JSON 文档与真实列两部分。"""
        meta_keys = {"name", "status", "statusCode", "sortNo", "sort_no"}
        payload = {k: v for k, v in body.items() if k not in meta_keys | {"id"}}
        meta = {
            "name": str(body.get("name") or payload.get("title") or "")[:256],
            "status": int(body.get("status", body.get("statusCode", 0)) or 0),
            "sort_no": int(body.get("sortNo", body.get("sort_no", 0)) or 0),
        }
        return payload, meta

    async def create_item(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        payload, meta = _split_payload(body)
        row = DashboardResource(
            resource=resource,
            name=meta["name"],
            status=meta["status"],
            sort_no=meta["sort_no"],
            payload=json.dumps(payload, ensure_ascii=False, default=str),
            create_user_id=body.get("createUserId") or _principal_id(request),
        )
        session.add(row)
        await session.flush()
        await _fresh(session, row)
        result = await _finish(session, [store_to_dict(row)])
        return JsonResult(data=result[0])

    async def update_item(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        item_id = body.get("id") or request.query_params.get("id")
        if not item_id:
            return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="id required")
        row = await session.get(DashboardResource, int(item_id))
        if not row or row.resource != resource:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        payload, meta = _split_payload(body)
        try:
            existing = json.loads(row.payload or "{}")
        except json.JSONDecodeError:
            existing = {}
        # 与旧文档合并，而不是整份替换：局部提交不应抹掉未提交的字段。
        existing.update(payload)
        row.payload = json.dumps(existing, ensure_ascii=False, default=str)
        if body.get("name") is not None:
            row.name = meta["name"]
        if body.get("status") is not None or body.get("statusCode") is not None:
            row.status = meta["status"]
        if body.get("sortNo") is not None or body.get("sort_no") is not None:
            row.sort_no = meta["sort_no"]
        update_user_id = _principal_id(request)
        if update_user_id:
            existing["updateUserId"] = update_user_id
            row.payload = json.dumps(existing, ensure_ascii=False, default=str)
        await session.flush()
        await _fresh(session, row)
        result = await _finish(session, [store_to_dict(row)])
        return JsonResult(data=result[0])

    async def delete_item(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        item_id = body.get("id") or request.query_params.get("id")
        if not item_id:
            return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="id required")
        row = await session.get(DashboardResource, int(item_id))
        if not row or row.resource != resource:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        await session.delete(row)
        await session.flush()
        return JsonResult(data={"id": int(item_id), "deleted": True})

    async def update_status(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        item_id = body.get("id")
        status = body.get("status", body.get("statusCode"))
        if not item_id or status is None:
            return JsonResult(success=False, errorCode=ErrorCode.INVALID_PARAM, message="id/status required")
        row = await session.get(DashboardResource, int(item_id))
        if not row or row.resource != resource:
            return JsonResult(success=False, errorCode=ErrorCode.NOT_FOUND, message="Not found")
        row.status = int(status)
        await session.flush()
        await _fresh(session, row)
        return JsonResult(data=store_to_dict(row))

    async def update_sort(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        items = body.get("items") or ([body] if body.get("id") else [])
        updated = 0
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            row = await session.get(DashboardResource, int(item["id"]))
            if row is not None:
                row.sort_no = int(item.get("sortNo", item.get("sort_no", 0)) or 0)
                updated += 1
        await session.flush()
        return JsonResult(data={"updated": updated})

    async def batch_delete(request: Request, session: AsyncSession = Depends(get_db)) -> JsonResult:
        body = await _body(request)
        ids = [int(x) for x in (body.get("ids") or []) if str(x).isdigit()]
        deleted = 0
        for item_id in ids:
            row = await session.get(DashboardResource, item_id)
            if row is not None and row.resource == resource:
                await session.delete(row)
                deleted += 1
        await session.flush()
        return JsonResult(data={"deleted": deleted})

    return {
        "list": list_items,
        "get": get_item,
        "create": create_item,
        "update": update_item,
        "delete": delete_item,
        "update_status": update_status,
        "update_sort": update_sort,
        "list_all": list_all,
        "batch_delete": batch_delete,
    }


def register_resource_routes(
    router: APIRouter,
    resource: str,
    handlers: dict[str, Any],
    *,
    aliases: tuple[str, ...] = (),
) -> None:
    """为一个资源注册标准动作集合（含别名前缀）。

    顺序有讲究：静态子路径（``/list``、``/create``……）必须先注册，动态的
    ``/{item_id}`` 最后注册，否则它会把 ``/list`` 当成 id 匹配掉。
    """
    for base in (f"/{resource}", *[f"/{a}" for a in aliases]):
        name_base = base.strip("/").replace("/", "_")

        router.add_api_route(
            f"{base}/list", handlers["list"], methods=["GET", "POST"],
            name=f"{name_base}_list", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/list_all", handlers["list_all"], methods=["GET", "POST"],
            name=f"{name_base}_list_all", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/create", handlers["create"], methods=["POST"],
            name=f"{name_base}_create", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/update", handlers["update"], methods=["POST"],
            name=f"{name_base}_update", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/delete", handlers["delete"], methods=["POST"],
            name=f"{name_base}_delete", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/update_status", handlers["update_status"], methods=["POST"],
            name=f"{name_base}_update_status", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/update_sort", handlers["update_sort"], methods=["POST"],
            name=f"{name_base}_update_sort", response_model=JsonResult,
        )
        router.add_api_route(
            f"{base}/batch_delete", handlers["batch_delete"], methods=["POST"],
            name=f"{name_base}_batch_delete", response_model=JsonResult,
        )
        # 动态路由最后注册，保证上面的静态路径优先匹配。
        router.add_api_route(
            f"{base}/{{item_id}}", handlers["get"], methods=["GET"],
            name=f"{name_base}_get", response_model=JsonResult,
        )


def build_dashboard_router(extra_router: APIRouter | None = None) -> APIRouter:
    """组装后台路由：手写的特殊接口在前，生成的通用 CRUD 在后。

    ``extra_router`` 里是发布、转接、审核这类特殊端点，它们必须先于生成的
    ``/{resource}/{id}`` 注册，否则会被动态段当成 id 吞掉。
    """
    router = APIRouter()

    if extra_router is not None:
        # 手写的静态特殊路由必须先于动态的 /{resource}/{id} 注册。
        router.include_router(extra_router)

    for resource, model in RESOURCE_MODELS.items():
        register_resource_routes(router, resource, _table_handlers(model, resource))

    for resource, store_name in STORE_RESOURCES.items():
        register_resource_routes(router, resource, _store_handlers(store_name))

    return router
