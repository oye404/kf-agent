"""Asset upload contract (``uploadAsset`` → ``/api/dashboard/asset/create``).

The front end posts ``multipart/form-data`` (``file`` + optional ``prefix``) and
expects an ``AdminAsset`` back. ``asset`` sits in ``STORE_RESOURCES``, so the
generic handler used to answer this route — ``request.json()`` on a multipart
body yields ``{}``, which wrote an empty row and left the editor with a broken
image. These tests pin the multipart path, the stored metadata, and the fact
that the returned ``url`` is actually fetchable.
"""

from __future__ import annotations

import pytest

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"


async def _upload(client, *, filename: str = "logo.png", prefix: str | None = None):
    data = {"prefix": prefix} if prefix is not None else None
    return await client.post(
        "/api/dashboard/asset/create",
        files={"file": (filename, PNG, "image/png")},
        data=data,
    )


@pytest.mark.asyncio
async def test_asset_create_accepts_multipart_and_returns_admin_asset(create_crud_client):
    client = create_crud_client
    response = await _upload(client)
    body = response.json()

    assert body["success"] is True, body
    asset = body["data"]
    # AdminAsset fields the picker/editor read.
    assert asset["id"] > 0
    assert asset["assetId"]
    assert asset["provider"] == "local"
    assert asset["filename"] == "logo.png"
    assert asset["fileSize"] == len(PNG)
    assert asset["mimeType"] == "image/png"
    assert asset["url"].startswith("/uploads/")
    assert asset["url"].endswith(".png")
    assert asset["status"] == 0
    assert "createdAt" in asset and "updatedAt" in asset


@pytest.mark.asyncio
async def test_asset_create_persists_metadata_for_the_list_page(create_crud_client):
    client = create_crud_client
    created = (await _upload(client, filename="banner.jpg", prefix="support/docs")).json()["data"]

    listed = (
        await client.get("/api/dashboard/asset/list", params={"page": 1, "limit": 20})
    ).json()["data"]["results"]
    assert len(listed) == 1
    row = listed[0]
    assert row["id"] == created["id"]
    assert row["filename"] == "banner.jpg"
    assert row["fileSize"] == len(PNG)
    assert row["url"] == created["url"]
    # The generic store layer manages these columns; the custom handler has to
    # fill them the same way or the table renders an empty creator cell.
    assert row["name"] == "banner.jpg"


@pytest.mark.asyncio
async def test_asset_create_rejects_missing_file(create_crud_client):
    client = create_crud_client
    response = await client.post("/api/dashboard/asset/create", data={"prefix": "x"})
    # FastAPI validation: the handler declares ``file`` as required.
    # 校验失败统一转成 HTTP 200 + errorCode=100001（全站 JsonResult 约定）。
    body = response.json()
    assert body["success"] is False and body["errorCode"] == 100001


@pytest.mark.asyncio
async def test_uploaded_file_is_served_from_the_uploads_mount(create_crud_client):
    """``/uploads`` was never mounted, so every preview 404'd."""
    client = create_crud_client
    url = (await _upload(client)).json()["data"]["url"]

    served = await client.get(url)
    assert served.status_code == 200
    assert served.content == PNG
