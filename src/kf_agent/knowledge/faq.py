"""FAQ 实体辅助逻辑（需求 P2-6）。

一问一答的 FAQ 以实体形式存在 ``t_knowledge_faq``，同时镜像到
``t_knowledge_chunk``（``chunk_type='faq'``、带 ``faq_id``），这样检索链路无需
为 FAQ 单开分支——FAQ 对检索器来说就是普通的块。本模块负责这份镜像的维护，
以及 xlsx/csv 导入与工作簿导出。

关键不变量：FAQ 的启用状态映射到镜像块的 ``status``（1 可检索 / 2 停用），
任何改动词典或状态的写路径都必须调用 ``sync_faq_chunk``，否则检索结果会与
后台配置不一致。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from kf_agent.models.knowledge import KnowledgeChunk, KnowledgeFaq

logger = logging.getLogger(__name__)

_QUESTION_HEADERS = {"question", "问题", "提问", "标准问题"}
_ANSWER_HEADERS = {"answer", "答案", "回答", "标准答案"}
_SIMILAR_HEADERS = {"similar", "similarquestions", "相似问题", "相似问法"}

#: xlsx 是 zip 容器，文件头固定为 PK\x03\x04；用它区分表格与纯文本 CSV。
_XLSX_SIGNATURE = b"PK\x03\x04"


def parse_json_list(raw: str | None) -> list[str]:
    """把 JSON 数组字符串解析成去空白后的字符串列表；任何异常形态都返回空列表。"""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _chunk_content(question: str, answer: str, similar: Iterable[str]) -> str:
    """拼出镜像块的文本：问题 + 相似问法 + 答案。

    相似问法放在答案前面，是为了让它们在"块截断到 4000 字"时优先保留——
    问法撑不住召回，答案再准确也没用。
    """
    parts = [question, *similar, answer]
    return "\n".join(part for part in parts if part)[:4000]


async def sync_faq_chunk(session, faq: KnowledgeFaq) -> KnowledgeChunk:
    """创建或刷新 ``faq`` 对应的检索镜像块。

    有则更新、无则新建（一个 FAQ 恒对应一个块）。状态映射是反向的：
    FAQ 的 ``status == 0`` 表示启用，镜像块用 1 表示可检索，故写成
    ``1 if faq.status == 0 else 2``。
    """
    similar = parse_json_list(faq.similar_questions)
    content = _chunk_content(faq.question, faq.answer, similar)
    chunk = (
        await session.execute(
            select(KnowledgeChunk).where(KnowledgeChunk.faq_id == faq.id)
        )
    ).scalars().first()
    now = datetime.now(UTC)
    if chunk is None:
        chunk = KnowledgeChunk(
            knowledge_base_id=faq.knowledge_base_id,
            document_id=None,
            faq_id=faq.id,
            chunk_no=0,
            title=faq.question[:256],
            content=content,
            content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            char_count=len(content),
            token_count=max(len(content) // 4, 1),
            chunk_type="faq",
            provider="lexical",
            status=1 if faq.status == 0 else 2,
            vector_id="",
            created_at=now,
            updated_at=now,
        )
        session.add(chunk)
    else:
        chunk.knowledge_base_id = faq.knowledge_base_id
        chunk.title = faq.question[:256]
        chunk.content = content
        chunk.content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        chunk.char_count = len(content)
        chunk.token_count = max(len(content) // 4, 1)
        chunk.status = 1 if faq.status == 0 else 2
        chunk.updated_at = now
    faq.index_status = "indexed"
    faq.indexed_at = now
    faq.index_error = ""
    await session.flush()
    return chunk


async def delete_faq_chunk(session, faq_id: int) -> None:
    """删除 FAQ 的镜像块；FAQ 不存在镜像时静默返回。"""
    chunk = (
        await session.execute(
            select(KnowledgeChunk).where(KnowledgeChunk.faq_id == faq_id)
        )
    ).scalars().first()
    if chunk is not None:
        await session.delete(chunk)


async def increment_faq_hits(session, hits: list[dict[str, Any]]) -> None:
    """为本次检索命中的 FAQ 累加命中次数。

    只统计 ``chunk_type='faq'`` 的块；同一个 FAQ 在一次结果里出现多次也只加一次——
    这里的指标是"被问到的次数"，不是"被召回的块数"。
    """
    chunk_ids = [int(hit["id"]) for hit in hits if hit.get("id")]
    if not chunk_ids:
        return
    faq_ids = (
        (
            await session.execute(
                select(KnowledgeChunk.faq_id).where(
                    KnowledgeChunk.id.in_(chunk_ids),
                    KnowledgeChunk.chunk_type == "faq",
                    KnowledgeChunk.faq_id.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for faq_id in {int(x) for x in faq_ids}:
        faq = await session.get(KnowledgeFaq, faq_id)
        if faq is not None:
            faq.hit_count = int(faq.hit_count or 0) + 1
    if faq_ids:
        await session.flush()


def _normalize_header(value: Any) -> str:
    """表头规范化：去空白与分隔符后转小写，让 "Question"、"question"、"question_" 视为同名列。"""
    return re.sub(r"[\s_\-]+", "", str(value or "").strip().lower())


def _read_xlsx(content: bytes) -> list[list[Any]]:
    """只读模式读取第一个工作表的全部行。"""
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    workbook.close()
    return rows


def _read_csv(content: bytes) -> list[list[Any]]:
    """按 UTF-8（带 BOM）解码 CSV；非法字节忽略而不是报错，避免一个坏字符让整份导入失败。"""
    import csv

    text = content.decode("utf-8-sig", errors="ignore")
    return [list(row) for row in csv.reader(io.StringIO(text))]


def parse_faq_rows(
    content: bytes, mapping: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """把上传的 xlsx/csv 解析成 ``{row, question, answer, similar}`` 列表。

    表头匹配不区分大小写；``mapping`` 可显式指定列名
    （如 ``{"question": "标题", "answer": "内容"}``）。若表头里既认不出问题列
    也认不出答案列，则退化为"前三列按位置取"——这条兜底是为了兼容没有表头的
    历史文件，但此时首行会被当作数据而非表头。
    """
    mapping = mapping or {}
    rows = _read_xlsx(content) if content.startswith(_XLSX_SIGNATURE) else _read_csv(content)
    if not rows:
        return []

    header = rows[0]
    normalized = [_normalize_header(cell) for cell in header]
    columns: dict[str, int] = {}
    for key, names in (
        ("question", _QUESTION_HEADERS),
        ("answer", _ANSWER_HEADERS),
        ("similar", _SIMILAR_HEADERS),
    ):
        wanted = mapping.get(key)
        if wanted:
            target = _normalize_header(wanted)
            columns[key] = next(
                (i for i, name in enumerate(normalized) if name == target), -1
            )
        else:
            columns[key] = next((i for i, name in enumerate(normalized) if name in names), -1)

    header_like = columns.get("question", -1) >= 0 or columns.get("answer", -1) >= 0
    if header_like:
        body = rows[1:]
        # 只要认出任意一列就认定首行是表头，缺失的另一列按 0/1 位置补齐。
        if columns.get("question", -1) < 0:
            columns["question"] = 0
        if columns.get("answer", -1) < 0:
            columns["answer"] = 1
    else:
        body = rows
        columns = {"question": 0, "answer": 1, "similar": 2}

    def cell(row: list[Any], key: str) -> str:
        index = columns.get(key, -1)
        if index < 0 or index >= len(row):
            return ""
        return str(row[index] or "").strip()

    parsed: list[dict[str, Any]] = []
    # 行号按"文件里的真实行"计算（有表头则从 2 起），便于用户对着 Excel 定位错误。
    for offset, row in enumerate(body, start=2 if header_like else 1):
        question = cell(row, "question")
        if not question:
            continue
        similar_raw = cell(row, "similar")
        similar = [
            item.strip()
            for item in re.split(r"[\n,，;；|]+", similar_raw)
            if item.strip()
        ]
        parsed.append(
            {
                "row": offset,
                "question": question,
                "answer": cell(row, "answer"),
                "similar": similar,
            }
        )
    return parsed


async def import_faq_rows(
    session,
    *,
    knowledge_base_id: int,
    rows: list[dict[str, Any]],
    mode: str = "append",
) -> dict[str, Any]:
    """批量写入 FAQ，按 ``(knowledge_base_id, question)`` 去重。

    ``append`` 模式遇到已存在的问题直接跳过；``overwrite`` 模式覆盖答案与相似问法。
    单行失败只记录进 ``errors`` 并继续处理后续行——批量导入的可用性依赖于
    "部分成功"，而不是一条脏数据让整批回滚。
    """
    mode = "overwrite" if mode == "overwrite" else "append"
    created = updated = skipped = failed = 0
    errors: list[dict[str, Any]] = []
    for row in rows:
        question = str(row.get("question") or "").strip()
        if not question:
            continue
        try:
            existing = (
                await session.execute(
                    select(KnowledgeFaq).where(
                        KnowledgeFaq.knowledge_base_id == knowledge_base_id,
                        KnowledgeFaq.question == question[:512],
                    )
                )
            ).scalars().first()
            similar = [str(x).strip() for x in row.get("similar") or [] if str(x).strip()]
            if existing is not None:
                if mode != "overwrite":
                    skipped += 1
                    continue
                existing.answer = str(row.get("answer") or "")
                existing.similar_questions = json.dumps(similar, ensure_ascii=False)
                await session.flush()
                await sync_faq_chunk(session, existing)
                updated += 1
                continue
            faq = KnowledgeFaq(
                knowledge_base_id=knowledge_base_id,
                question=question[:512],
                answer=str(row.get("answer") or ""),
                # 相似问法存 JSON 数组：条目数量不固定，结构化存储便于后续精确读改。
                similar_questions=json.dumps(similar, ensure_ascii=False),
                status=0,
            )
            session.add(faq)
            # 先 flush 拿到 faq.id，镜像块需要用它做外键。
            await session.flush()
            await sync_faq_chunk(session, faq)
            created += 1
        except Exception as exc:  # noqa: BLE001 - 逐行报错并继续导入
            failed += 1
            errors.append({"row": int(row.get("row") or 0), "message": str(exc)[:200]})
    return {
        "total": len(rows),
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "imported": created + updated,
        "knowledgeBaseId": knowledge_base_id,
    }


def build_faq_workbook(rows: list[dict[str, Any]]) -> bytes:
    """按导入器能识别的列结构与表头导出 FAQ，保证"导出再导入"可无损往返。"""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "FAQ"
    sheet.append(["问题", "答案", "相似问题"])
    for row in rows:
        sheet.append(
            [
                row.get("question") or "",
                row.get("answer") or "",
                "\n".join(row.get("similar") or []),
            ]
        )
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def parse_mapping(raw: Any) -> dict[str, str]:
    """把列映射参数（字典或 JSON 字符串）规整成字典；非法输入返回空映射。"""
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if v}
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items() if v}


__all__ = [
    "build_faq_workbook",
    "delete_faq_chunk",
    "import_faq_rows",
    "increment_faq_hits",
    "parse_faq_rows",
    "parse_json_list",
    "parse_mapping",
    "sync_faq_chunk",
]
