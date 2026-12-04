"""对象存储抽象（P2-4）。

过去上传的文件被每个副本各自写到 ``/tmp/kf-agent-uploads``，结果容器重启或
多实例部署就会丢文件。``get_storage()`` 按配置返回两种实现之一：

* :class:`LocalStorage` —— 笔记本/测试环境行为不变：文件落在
  ``settings.upload_dir`` 下，经 ``/uploads/<key>`` 提供访问；
* :class:`OSSStorage` —— 阿里云 OSS，返回带时效的签名 URL。

上层只依赖 ``StoredObject`` 契约，从不直接碰文件系统，因此切换后端对业务代码透明。
失败模式：OSS 模式缺少必要配置或依赖时会**在构造时就明确报错**（快速失败），
而不是等到第一次上传才暴露问题。
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from kf_agent.config import settings

# 仅允许字母数字、下划线、点、斜杠、连字符；其余字符一律剔除，用作路径/对象键清洗。
_SAFE_KEY = re.compile(r"[^A-Za-z0-9_./-]")


def safe_key(key: str) -> str:
    """归一化对象键，并拒绝路径穿越。"""
    cleaned = _SAFE_KEY.sub("", (key or "").replace("\\", "/")).lstrip("/")
    # 丢弃空段、"."、".."：这是防目录穿越的关键一步，务必在拼路径前完成。
    parts = [part for part in cleaned.split("/") if part not in ("", ".", "..")]
    if not parts:
        raise ValueError("empty storage key")
    return "/".join(parts)


@dataclass(frozen=True)
class StoredObject:
    key: str
    url: str
    provider: str
    size: int
    content_type: str
    #: 签名 URL 的有效期；公开 URL 或本地 URL 时为 ``None``。
    expires_at: datetime | None = None


class Storage(Protocol):
    provider: str

    async def put(self, key: str, content: bytes, content_type: str) -> StoredObject: ...

    async def read(self, key: str) -> bytes: ...

    async def url(self, key: str) -> str: ...

    async def exists(self, key: str) -> bool: ...


class LocalStorage:
    provider = "local"

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or settings.upload_dir)

    def _path(self, key: str) -> Path:
        # 所有落盘路径都必须经 safe_key 归一化，根目录之下不会逃逸。
        return self.root / safe_key(key)

    async def put(self, key: str, content: bytes, content_type: str) -> StoredObject:
        key = safe_key(key)
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        # 同步写盘丢到线程池，避免阻塞事件循环。
        await asyncio.to_thread(target.write_bytes, content)
        return StoredObject(
            key=key,
            url=self._url(key),
            provider=self.provider,
            size=len(content),
            content_type=content_type,
        )

    async def read(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def url(self, key: str) -> str:
        return self._url(safe_key(key))

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._path(key).exists)

    @staticmethod
    def _url(key: str) -> str:
        # 本地模式的 URL 由静态路由统一提供，不需要签名。
        return f"/uploads/{key}"


class OSSStorage:
    """阿里云 OSS。``oss2`` 按需延迟导入，本地模式不付出额外成本。"""

    provider = "oss"

    def __init__(self) -> None:
        self._bucket = None
        # 构造即校验：把"缺配置"提前到启动期暴露，而不是等到用户上传时才发现。
        missing = [
            name
            for name, value in (
                ("oss_endpoint", settings.oss_endpoint),
                ("oss_bucket", settings.oss_bucket),
                ("oss_access_key_id", settings.oss_access_key_id),
                ("oss_access_key_secret", settings.oss_access_key_secret),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(
                "OSS storage is not configured: " + ", ".join(f"KF_AGENT_{name.upper()}" for name in missing)
            )
        if importlib.util.find_spec("oss2") is None:
            raise RuntimeError("oss2 is not installed; run `uv add oss2`")

    def _get_bucket(self):
        # 桶对象惰性构造并缓存，复用同一个鉴权与连接配置。
        if self._bucket is None:
            import oss2

            auth = oss2.Auth(settings.oss_access_key_id, settings.oss_access_key_secret)
            self._bucket = oss2.Bucket(auth, settings.oss_endpoint, settings.oss_bucket)
        return self._bucket

    def _signed_url(self, key: str) -> tuple[str, datetime | None]:
        # 有效期下限 60 秒，防止配置成 0/负数导致 URL 刚生成就失效。
        ttl = max(int(settings.oss_signed_url_ttl_seconds or 3600), 60)
        if settings.oss_public_base_url:
            # 配置了公共访问域名时直接用公共 URL，无需签名，也就不存在过期时间。
            base = settings.oss_public_base_url.rstrip("/")
            return f"{base}/{key}", None
        bucket = self._get_bucket()
        return bucket.sign_url("GET", key, ttl), datetime.now(UTC) + timedelta(seconds=ttl)

    async def put(self, key: str, content: bytes, content_type: str) -> StoredObject:
        key = safe_key(key)
        bucket = self._get_bucket()

        def _put() -> None:
            bucket.put_object(key, content, headers={"Content-Type": content_type})

        await asyncio.to_thread(_put)
        url, expires_at = await asyncio.to_thread(self._signed_url, key)
        return StoredObject(
            key=key,
            url=url,
            provider=self.provider,
            size=len(content),
            content_type=content_type,
            expires_at=expires_at,
        )

    async def read(self, key: str) -> bytes:
        bucket = self._get_bucket()
        result = await asyncio.to_thread(bucket.get_object, safe_key(key))
        return await asyncio.to_thread(result.read)

    async def url(self, key: str) -> str:
        url, _expires = await asyncio.to_thread(self._signed_url, safe_key(key))
        return url

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._get_bucket().object_exists, safe_key(key))


def get_storage() -> Storage:
    if settings.storage_backend == "oss":
        return OSSStorage()
    return LocalStorage()
