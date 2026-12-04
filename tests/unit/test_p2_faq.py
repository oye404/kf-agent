"""P2-6: FAQ is an entity — xlsx import/export, dedupe, enable/disable, hits."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook, load_workbook


def _xlsx(rows: list[list[str]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def _kb(client, name: str = "FAQ库") -> int:
    response = (
        await client.post("/api/dashboard/knowledge-base/create", json={"name": name})
    ).json()
    return response["data"]["id"]


@pytest.mark.asyncio
async def test_json_import_dedupes_and_overwrites(create_crud_client):
    client = create_crud_client
    kb_id = await _kb(client)
    payload = {
        "knowledgeBaseId": kb_id,
        "items": [{"question": "如何退款", "answer": "在订单页申请", "similarQuestions": ["退款流程"]}],
    }
    first = (await client.post("/api/dashboard/knowledge-faq/import", json=payload)).json()["data"]
    assert first["created"] == 1 and first["imported"] == 1

    second = (await client.post("/api/dashboard/knowledge-faq/import", json=payload)).json()["data"]
    assert second["created"] == 0 and second["skipped"] == 1

    overwrite = (
        await client.post(
            "/api/dashboard/knowledge-faq/import",
            json={**payload, "mode": "overwrite", "items": [{"question": "如何退款", "answer": "新答案"}]},
        )
    ).json()["data"]
    assert overwrite["updated"] == 1

    listed = (
        await client.post("/api/dashboard/knowledge-faq/list", json={"page": 1})
    ).json()["data"]["results"]
    assert len(listed) == 1
    assert listed[0]["answer"] == "新答案"
    assert listed[0]["similarQuestions"] == []
    assert listed[0]["knowledgeBaseName"] == "FAQ库"
    assert listed[0]["statusName"] == "启用"


@pytest.mark.asyncio
async def test_xlsx_import_maps_columns(create_crud_client):
    client = create_crud_client
    kb_id = await _kb(client, "Excel库")
    content = _xlsx(
        [
            ["标题", "内容", "相似问法"],
            ["如何改地址", "联系客服修改", "地址写错了"],
            ["", "空问题被跳过", ""],
        ]
    )
    response = await client.post(
        "/api/dashboard/knowledge-faq/import",
        data={
            "knowledgeBaseId": str(kb_id),
            "mode": "append",
            "mapping": '{"question": "标题", "answer": "内容", "similar": "相似问法"}',
        },
        files={
            "file": (
                "faq.xlsx",
                content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    data = response.json()["data"]
    assert data["total"] == 1
    assert data["created"] == 1
    assert data["failed"] == 0


@pytest.mark.asyncio
async def test_export_round_trips_into_another_kb(create_crud_client):
    client = create_crud_client
    source_id = await _kb(client, "导出源")
    target_id = await _kb(client, "导出目标")
    await client.post(
        "/api/dashboard/knowledge-faq/import",
        json={
            "knowledgeBaseId": source_id,
            "items": [
                {"question": "多久发货", "answer": "48 小时内", "similarQuestions": ["发货时间"]}
            ],
        },
    )

    exported = await client.get(
        "/api/dashboard/knowledge-faq/export", params={"knowledgeBaseId": source_id}
    )
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument"
    )
    sheet = load_workbook(io.BytesIO(exported.content)).active
    assert [cell.value for cell in sheet[1]] == ["问题", "答案", "相似问题"]

    imported = await client.post(
        "/api/dashboard/knowledge-faq/import",
        data={"knowledgeBaseId": str(target_id), "mode": "append"},
        files={"file": ("faq.xlsx", exported.content)},
    )
    assert imported.json()["data"]["created"] == 1
    rows = (
        await client.post(
            "/api/dashboard/knowledge-faq/list", json={"knowledgeBaseId": target_id}
        )
    ).json()["data"]["results"]
    assert rows[0]["question"] == "多久发货"
    assert rows[0]["similarQuestions"] == ["发货时间"]


@pytest.mark.asyncio
async def test_template_is_a_real_workbook(create_crud_client):
    client = create_crud_client
    response = await client.get("/api/dashboard/knowledge-faq/import_template")
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet.max_row >= 2
    assert sheet.cell(row=1, column=1).value == "问题"


@pytest.mark.asyncio
async def test_disable_hides_the_faq_and_hits_are_counted(create_crud_client, monkeypatch):
    from kf_agent.knowledge import service as knowledge_service

    async def no_embedding(_texts):
        return None

    monkeypatch.setattr(knowledge_service, "aembed", no_embedding)
    client = create_crud_client
    kb_id = await _kb(client, "命中库")
    imported = (
        await client.post(
            "/api/dashboard/knowledge-faq/import",
            json={
                "knowledgeBaseId": kb_id,
                "items": [{"question": "礼包多久到账", "answer": "5 分钟内到账"}],
            },
        )
    ).json()["data"]
    assert imported["created"] == 1

    hits = (
        await client.post(
            "/api/dashboard/knowledge-retrieve/debug/search",
            json={"query": "礼包多久到账", "knowledgeBaseId": kb_id},
        )
    ).json()["data"]["hits"]
    assert hits and "5 分钟" in hits[0]["text"]

    faq_id = (
        await client.post(
            "/api/dashboard/knowledge-faq/list", json={"knowledgeBaseId": kb_id}
        )
    ).json()["data"]["results"][0]["id"]
    await client.post("/api/dashboard/knowledge-faq/update_status", json={"id": faq_id, "status": 1})
    disabled = (
        await client.post(
            "/api/dashboard/knowledge-retrieve/debug/search",
            json={"query": "礼包多久到账", "knowledgeBaseId": kb_id},
        )
    ).json()["data"]["hits"]
    assert disabled == []

    await client.post("/api/dashboard/knowledge-faq/update_status", json={"id": faq_id, "status": 0})
    async with client.test_factory() as session:
        from sqlalchemy import func, select

        from kf_agent.models.knowledge import KnowledgeFaq

        # A live agent retrieval (not the admin debug search) is what counts.
        await knowledge_service.retrieve_for_agent(
            session, "礼包多久到账", knowledge_ids=str(kb_id)
        )
        await session.commit()

        faq = await session.get(KnowledgeFaq, faq_id)
        assert faq.status == 0
        assert faq.hit_count >= 1
        assert (
            await session.execute(select(func.count()).select_from(KnowledgeFaq))
        ).scalar() == 1


@pytest.mark.asyncio
async def test_batch_delete_removes_the_mirror_chunk(create_crud_client):
    client = create_crud_client
    kb_id = await _kb(client, "删除库")
    await client.post(
        "/api/dashboard/knowledge-faq/import",
        json={"knowledgeBaseId": kb_id, "items": [{"question": "怎么注销", "answer": "联系客服"}]},
    )
    faq_id = (
        await client.post(
            "/api/dashboard/knowledge-faq/list", json={"knowledgeBaseId": kb_id}
        )
    ).json()["data"]["results"][0]["id"]

    deleted = (
        await client.post("/api/dashboard/knowledge-faq/batch_delete", json={"ids": [faq_id]})
    ).json()["data"]
    assert deleted["deleted"] == 1

    async with client.test_factory() as session:
        from sqlalchemy import select

        from kf_agent.models.knowledge import KnowledgeChunk, KnowledgeFaq

        assert (await session.execute(select(KnowledgeFaq))).scalars().all() == []
        assert (
            await session.execute(select(KnowledgeChunk).where(KnowledgeChunk.faq_id == faq_id))
        ).scalars().all() == []
