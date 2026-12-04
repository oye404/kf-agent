"""技能运行时。

背景：后台早就有"技能定义"编辑器和 ``AIAgent.skill_ids`` 字段，但绑定的技能
只在智能体列表里显示个名字，从未真正进入提示词——编辑器改了等于没改。

这个模块负责在每轮对话开始时把这些 id 真正兑现成两样东西：

* 把每个启用技能的 ``instruction``（附最多两条示例）拼进系统提示词；
* 把各技能 ``toolWhitelist`` 的并集作为可用工具的限制条件（仅当有技能声明了工具）。

注意"技能白名单为空"与"没有技能声明工具"是两种情况：前者不该把工具清空，
所以函数返回 ``None`` 表示不加限制，而不是返回空列表。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.models.agent import SkillDefinition


def parse_skill_ids(raw: str | int | list[Any] | None) -> list[int]:
    """把多种存储形态统一成去重后的整数列表。

    兼容 ``"1,2"``（逗号分隔字符串）、``[1, 2]``（JSON 数组）、``1``（单值），
    并顺便处理中文逗号——后台表单偶尔会提交全角逗号。
    非法值直接跳过而不是报错，一个脏 id 不该让整轮对话失败。
    """
    if raw is None:
        return []
    values: list[Any]
    if isinstance(raw, list):
        values = raw
    elif isinstance(raw, str):
        values = [part for part in raw.replace("，", ",").split(",") if part.strip()]
    else:
        values = [raw]
    result: list[int] = []
    for value in values:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0 and number not in result:
            result.append(number)
    return result


async def load_skills(
    session: AsyncSession | None, skill_ids: str | int | list[Any] | None
) -> list[dict[str, Any]]:
    """按 id 查出技能定义，已停用或不存在的自动跳过。"""
    ids = parse_skill_ids(skill_ids)
    if not ids or session is None:
        return []
    rows = (
        (
            await session.execute(
                select(SkillDefinition).where(SkillDefinition.id.in_(ids))
            )
        )
        .scalars()
        .all()
    )
    skills: list[dict[str, Any]] = []
    for row in rows:
        # 技能状态沿用项目约定：0 表示启用。
        if int(row.status or 0) != 0:
            continue
        skills.append(
            {
                "id": row.id,
                "name": row.name,
                "code": row.code,
                "description": row.description,
                "instruction": row.instruction,
                "examples": parse_json_list(row.examples),
                "toolWhitelist": parse_json_list(row.tool_whitelist),
                "remark": row.remark,
                "status": row.status,
            }
        )
    return skills


def parse_json_list(raw: str | None) -> list[Any]:
    """解析 JSON 数组列，任何异常都退化为空列表。"""
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def build_skill_instruction(skills: list[dict[str, Any]], max_chars: int = 4000) -> str:
    """拼出注入提示词的技能片段。

    每个技能一段：标题 + 指令正文 + 最多两条示例。示例只取两条是刻意的——
    示例太多会把系统提示词挤爆，反而挤掉真正重要的检索证据。
    整体再截断到 ``max_chars``（默认 4000 字符）兜底，防止有人写了长篇指令。
    """
    blocks: list[str] = []
    for skill in skills:
        name = str(skill.get("name") or "").strip()
        instruction = str(skill.get("instruction") or "").strip()
        if not instruction:
            continue
        block = f"## {name}\n{instruction}" if name else instruction
        examples = [str(x).strip() for x in (skill.get("examples") or []) if str(x).strip()]
        if examples:
            block += "\n示例：\n" + "\n".join(f"- {example}" for example in examples[:2])
        blocks.append(block)
    text = "\n\n".join(blocks)
    return text[:max_chars]


def skill_tool_whitelist(skills: list[dict[str, Any]]) -> list[str] | None:
    """取所有技能工具白名单的并集。

    返回 ``None`` 表示"不做限制"：一个技能的 ``toolWhitelist`` 是空数组时，
    语义是"这个技能不挑工具"，而不是"这个技能不许用任何工具"。
    若把它当成空限制传下去，智能体会突然一个工具都用不了。
    """
    names: list[str] = []
    for skill in skills:
        for name in skill.get("toolWhitelist") or skill.get("tool_whitelist") or []:
            value = str(name).strip()
            if value and value not in names:
                names.append(value)
    return names or None


__all__ = [
    "build_skill_instruction",
    "load_skills",
    "parse_json_list",
    "parse_skill_ids",
    "skill_tool_whitelist",
]
