"""Langfuse 提示词管理：按标签取回带版本的系统提示词。

系统的系统提示词可以放在 Langfuse 里而不是代码树里，带来三个好处：

* 在界面（或通过 SDK）修改提示词、发布新版本、把 ``production`` 标签移到新版本上，
  线上立即生效，不必改代码重新部署；
* 智能体每轮解析一次 ``production``，Langfuse 不可达或提示词不存在时回退到
  内置的 ``SYSTEM_PROMPT``——提示词服务故障绝不能中断客户对话；
* 模型生成会关联到实际使用的那个提示词版本，因此链路里能回答
  "这条回复是哪个版本的提示词产出的"。

可运行的版本切换与回滚示例见 ``scripts/langfuse_prompt_demo.py``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from kf_agent.infra import observability


@dataclass
class ManagedPrompt:
    """一条已解析的提示词，附带 SDK 原始对象。"""

    name: str
    version: int
    label: str | None
    text: str                              # 渲染后的纯文本，直接可当系统提示词用
    config: dict[str, Any] = field(default_factory=dict)  # 提示词侧配置（如模型参数）
    tags: list[str] = field(default_factory=list)
    raw: Any = None                        # 原始 SDK 对象，用于把生成关联到该版本

    def __str__(self) -> str:  # pragma: no cover - 调试辅助
        """打印成 ``名称@版本``，便于日志里一眼看出用的是哪个版本。"""
        return f"{self.name}@{self.version}"


def _render(prompt: Any, variables: dict[str, Any] | None = None) -> str:
    """把文本型或对话型提示词摊平成图所期望的单个字符串。

    Langfuse 支持两种提示词形态：
    * 文本型 —— 直接就是一段字符串（可带 ``{{变量}}`` 占位）；
    * 对话型 —— 一组带角色的消息，这里按 ``[角色] 内容`` 的形式拼起来。

    渲染失败时退回未渲染的模板：宁可把 ``{{name}}`` 原样交给模型，
    也不要因为少传一个变量就整轮报错。
    """
    payload = getattr(prompt, "prompt", None)
    if isinstance(payload, str):
        if variables:
            try:
                return prompt.compile(**variables)
            except Exception:  # noqa: BLE001 - 变量没传全就保留原始模板
                pass
        return payload
    if isinstance(payload, list):
        # 对话型提示词：把非占位消息拼起来，保留角色标签。
        try:
            compiled = prompt.compile(**variables) if variables else payload
        except Exception:  # noqa: BLE001
            compiled = payload
        parts: list[str] = []
        for message in compiled or []:
            if not isinstance(message, dict):
                continue
            role = message.get("role") or "message"
            content = message.get("content")
            if content:
                parts.append(f"[{role}] {content}")
        return "\n".join(parts)
    return ""


def get_prompt(
    name: str,
    *,
    label: str | None = "production",
    version: int | None = None,
    prompt_type: str = "text",
    variables: dict[str, Any] | None = None,
    fallback: str | None = None,
    max_retries: int = 1,
    fetch_timeout_seconds: float = 2.0,
    cache_ttl_seconds: int | None = None,
) -> ManagedPrompt | None:
    """按标签（或显式版本号）解析提示词。

    以下情况返回 ``None``：追踪未启用、请求失败、提示词不存在。
    调用方收到 ``None`` 就继续用内置默认值——这是本模块最重要的契约。
    SDK 内部有内存缓存，所以每轮调用一次的成本可以忽略。

    ``fetch_timeout_seconds`` 默认 2 秒：提示词服务变慢时不能让客户的对话跟着卡住，
    超时就当作"没有托管提示词"直接降级。
    """
    sdk = observability.client()
    if sdk is None or not name:
        return None
    try:
        prompt = sdk.get_prompt(
            name,
            version=version,
            # 指定了版本号就不要再传标签，两者同时给会以版本为准、标签无意义。
            label=None if version is not None else label,
            type=prompt_type,  # type: ignore[arg-type]
            fallback=fallback,
            max_retries=max_retries,
            fetch_timeout_seconds=fetch_timeout_seconds,
            cache_ttl_seconds=cache_ttl_seconds,
        )
    except Exception:  # noqa: BLE001 - 提示词管理属于尽力而为的增强能力
        return None

    text = _render(prompt, variables)
    if not text:
        # 渲染出空文本等同于"没有可用的提示词"，不能拿空串去替换系统提示词。
        return None
    config = getattr(prompt, "config", None)
    return ManagedPrompt(
        name=name,
        version=int(getattr(prompt, "version", 0) or 0),
        label=label,
        text=text,
        config=dict(config) if isinstance(config, dict) else {},
        tags=list(getattr(prompt, "tags", None) or []),
        raw=prompt,
    )


def configure_from_settings() -> ManagedPrompt | None:
    """按配置里的提示词名解析托管提示词；没配名字则返回 None（用内置提示词）。"""
    from kf_agent.config import settings

    if not settings.langfuse_prompt_name:
        return None
    return get_prompt(
        settings.langfuse_prompt_name,
        label=settings.langfuse_prompt_label or None,
        cache_ttl_seconds=settings.langfuse_prompt_cache_ttl_s,
    )
