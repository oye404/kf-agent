"""P2-4: storage abstraction — local mode, OSS signed URLs, migration script."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta

import pytest

from kf_agent import storage as storage_module
from kf_agent.storage import LocalStorage, OSSStorage, StoredObject, safe_key

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_safe_key_rejects_traversal():
    assert safe_key("image/a.png") == "image/a.png"
    assert safe_key("/images//../a.png") == "images/a.png"
    with pytest.raises(ValueError):
        safe_key("../../")


@pytest.mark.asyncio
async def test_local_storage_round_trips_under_the_upload_url(tmp_path):
    store = LocalStorage(tmp_path)
    stored = await store.put("image/logo.png", PNG, "image/png")
    assert stored.url == "/uploads/image/logo.png"
    assert stored.provider == "local"
    assert await store.exists("image/logo.png") is True
    assert await store.read("image/logo.png") == PNG
    assert (tmp_path / "image" / "logo.png").read_bytes() == PNG


class _FakeOSS:
    provider = "oss"
    objects: dict[str, bytes] = {}

    async def put(self, key, content, content_type):
        self.objects[key] = content
        return StoredObject(
            key=key,
            url=f"https://bucket.example.com/{key}?Signature=sig",
            provider="oss",
            size=len(content),
            content_type=content_type,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    async def read(self, key):
        return self.objects[key]

    async def url(self, key):
        return f"https://bucket.example.com/{key}?Signature=sig"

    async def exists(self, key):
        return key in self.objects


@pytest.mark.asyncio
async def test_oss_mode_returns_signed_urls(
    create_crud_client, monkeypatch, visitor_auth_headers
):
    from kf_agent.config import settings

    _FakeOSS.objects = {}
    monkeypatch.setattr(settings, "storage_backend", "oss")
    monkeypatch.setattr(storage_module, "OSSStorage", lambda: _FakeOSS())

    client = create_crud_client
    async with client.test_factory() as session:
        from kf_agent.models.conversation import Conversation

        conv = Conversation(
            customer_id=7777, customer_name="张三", status=1, service_mode=3
        )
        session.add(conv)
        await session.commit()
    response = await client.post(
        "/api/message/upload_image",
        headers=visitor_auth_headers,
        data={"conversationId": str(conv.id)},
        files={"file": ("photo.png", PNG, "image/png")},
    )
    data = response.json()["data"]
    assert data["provider"] == "oss"
    assert data["url"].startswith("https://bucket.example.com/")
    assert "Signature=" in data["url"]
    assert data["storageKey"].startswith("image/")
    assert data["preview"] == "data:image/png;base64," + base64.b64encode(PNG).decode()

    asset = (
        await client.post(
            "/api/dashboard/asset/create",
            data={"prefix": "support/docs"},
            files={"file": ("manual.pdf", b"%PDF-1.4", "application/pdf")},
        )
    ).json()["data"]
    assert asset["provider"] == "oss"
    assert asset["url"].startswith("https://bucket.example.com/support/docs/")


@pytest.mark.asyncio
async def test_oss_client_signs_urls_with_the_bucket(monkeypatch):
    from kf_agent.config import settings

    class FakeBucket:
        def __init__(self):
            self.objects: dict[str, bytes] = {}

        def put_object(self, key, content, headers=None):
            self.objects[key] = content

        def sign_url(self, method, key, expires):
            return f"https://oss.example.com/{key}?Expires={expires}"

        def object_exists(self, key):
            return key in self.objects

    bucket = FakeBucket()
    monkeypatch.setattr(settings, "storage_backend", "oss")
    monkeypatch.setattr(settings, "oss_endpoint", "https://oss-cn-hangzhou.aliyuncs.com")
    monkeypatch.setattr(settings, "oss_bucket", "kf-test")
    monkeypatch.setattr(settings, "oss_access_key_id", "id")
    monkeypatch.setattr(settings, "oss_access_key_secret", "secret")
    monkeypatch.setattr(settings, "oss_public_base_url", None)
    monkeypatch.setattr(settings, "oss_signed_url_ttl_seconds", 600)
    monkeypatch.setattr(OSSStorage, "_get_bucket", lambda self: bucket)

    client = OSSStorage()
    stored = await client.put("image/a.png", PNG, "image/png")
    assert "Expires=600" in stored.url
    assert stored.expires_at is not None
    assert await client.exists("image/a.png") is True


@pytest.mark.asyncio
async def test_oss_requires_configuration(monkeypatch):
    from kf_agent.config import settings

    monkeypatch.setattr(settings, "storage_backend", "oss")
    monkeypatch.setattr(settings, "oss_endpoint", None)
    with pytest.raises(RuntimeError, match="not configured"):
        OSSStorage()


