"""坐席团队的值班时间窗辅助（需求 P1-4）。

一条排班记录就是一个具体的时间窗（后台只允许单日窗口）。时间一律使用
**无时区的本地钟表时间**：表单的 ``datetime-local`` 输入不带时区，运营填
09:00–18:00 指的是办公室墙上时钟。如果拿 ``datetime.now(UTC)`` 去比，
每个时间窗都会被服务器的 UTC 偏移整体挪动，因此比较的两侧都保持无时区本地时间。

这条约束贯穿整个模块：所有入库、解析、比较的入口都必须先过 ``to_naive_local``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.organization import AgentTeamSchedule

_FORMATS = (
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
)


def to_naive_local(value: datetime) -> datetime:
    """把带时区的时间转成本地时区后去掉时区，以便与无时区的排班列比较。"""
    if value.tzinfo is not None:
        value = value.astimezone().replace(tzinfo=None)
    return value


def parse_schedule_datetime(value: Any) -> datetime | None:
    """解析后台提交、或 ``batch_generate`` 生成的各类时间表示。

    空输入返回 ``None``；无法识别时抛 ``ValueError``，让 CRUD 层可以回
    ``INVALID_PARAM``，而不是把一条坏时间窗写进库。先试 ISO 解析、
    再按已知的几种格式逐个尝试——后台历史版本提交过不带秒/不带 T 的变体。
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return to_naive_local(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return to_naive_local(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        pass
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"invalid datetime: {value!r}")


def window_covers(start_at: datetime | None, end_at: datetime | None, at: datetime) -> bool:
    """判断时刻 ``at`` 是否落在 ``[start_at, end_at)`` 半开区间内。

    区间右端取开，避免相邻两个时间窗（18:00 结束 / 18:00 开始）在交界处同时命中。
    """
    if start_at is None or end_at is None:
        return False
    start = to_naive_local(start_at)
    end = to_naive_local(end_at)
    moment = to_naive_local(at)
    return start <= moment < end


async def team_duty_map(
    session: AsyncSession,
    team_ids: list[int] | set[int],
    *,
    at: datetime | None = None,
) -> dict[int, bool]:
    """返回 ``{team_id: 是否值班}``。

    完全没有排班记录的团队视为"始终在岗"：新装环境还没排班，若因此拒绝所有
    转人工，看起来就像派单坏了。一旦某个团队有了任意一条时间窗，
    就只有落在有效窗内才算在岗——这种"从宽到严"的转折是刻意设计的，
    离线兜底逻辑正是为此准备。
    """
    at = at or datetime.now()
    ids = sorted({int(t) for t in team_ids if int(t or 0)})
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                select(AgentTeamSchedule).where(
                    AgentTeamSchedule.team_id.in_(ids),
                    AgentTeamSchedule.status == 0,
                )
            )
        )
        .scalars()
        .all()
    )
    configured = {int(row.team_id) for row in rows}
    active = {int(row.team_id) for row in rows if window_covers(row.start_at, row.end_at, at)}
    return {tid: (tid not in configured) or tid in active for tid in ids}


def schedule_payload(
    row: AgentTeamSchedule, team_names: dict[int, str] | None = None
) -> dict[str, Any]:
    """构造 ``AdminAgentTeamSchedule`` 消费的驼峰命名结构。

    同一语义同时输出 ``status``/``statusCode``、``createUserId``/``createdBy``，
    是为了兼容后台不同页面沿用的历史字段名，属于接口契约的一部分。
    """
    return {
        "id": row.id,
        "teamId": row.team_id,
        "teamName": (team_names or {}).get(int(row.team_id), ""),
        "date": row.start_at.strftime("%Y-%m-%d") if row.start_at else "",
        "startAt": row.start_at.isoformat() if row.start_at else "",
        "endAt": row.end_at.isoformat() if row.end_at else "",
        "remark": row.remark or "",
        "status": row.status,
        "statusCode": row.status,
        "sortNo": row.sort_no,
        "createUserId": row.create_user_id,
        "createdBy": row.create_user_id,
        "createTime": row.created_at.isoformat() if row.created_at else None,
        "updateTime": row.updated_at.isoformat() if row.updated_at else None,
    }


def parse_window(
    body: dict[str, Any],
) -> tuple[datetime | None, datetime | None]:
    """从请求体里读出 ``startAt``/``endAt``，或 ``batch_generate`` 的时段槽位。

    ``batch_preview`` 产出的是 ``{date, start, end}`` 形式的时段（如 ``09:00``），
    因此由生成器创建的排班不能要求另一套存储结构——这里负责把两种形态统一
    成同一种时间窗。
    """
    start_at = parse_schedule_datetime(body.get("startAt"))
    end_at = parse_schedule_datetime(body.get("endAt"))
    # 只给日期和时段时不带时区、也不带秒，统一拼成 ISO 后走同一套解析。
    if start_at is None and body.get("date"):
        start_clock = str(body.get("start") or body.get("startTime") or "00:00")[:5]
        start_at = parse_schedule_datetime(f"{body['date']}T{start_clock}")
    if end_at is None and body.get("date"):
        end_clock = str(body.get("end") or body.get("endTime") or "23:59")[:5]
        end_at = parse_schedule_datetime(f"{body['date']}T{end_clock}")
    return start_at, end_at


def utcnow_naive() -> datetime:
    """以无时区形式返回 UTC 当前时间，用于与"存的是无时区 UTC"的列对齐。"""
    return datetime.now(UTC).replace(tzinfo=None)


__all__ = [
    "parse_schedule_datetime",
    "parse_window",
    "schedule_payload",
    "team_duty_map",
    "to_naive_local",
    "utcnow_naive",
    "window_covers",
]
