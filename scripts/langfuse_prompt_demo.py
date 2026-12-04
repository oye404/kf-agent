"""Langfuse prompt version management — runnable example.

The story it tells:

1. publish ``v1`` of a system prompt and label it ``production``;
2. publish an improved ``v2`` as ``staging`` (production keeps serving v1);
3. promote ``staging`` -> ``production`` (a new version, no redeploy);
4. roll back by moving ``production`` onto v1 again;
5. resolve the prompt by label the same way the agent does, with a safe
   fallback when the prompt is missing.

Usage::

    uv run python scripts/langfuse_prompt_demo.py            # full demo
    uv run python scripts/langfuse_prompt_demo.py --reset    # start clean
    uv run python scripts/langfuse_prompt_demo.py --show     # current versions
    uv run python scripts/langfuse_prompt_demo.py --trace    # demo trace linking

Afterwards enable it for the agent::

    KF_AGENT_LANGFUSE_PROMPT_NAME=kf-agent-system-demo \
    KF_AGENT_LANGFUSE_PROMPT_LABEL=production \
    uv run uvicorn kf_agent.main:app --port 8000
"""

from __future__ import annotations

import argparse
import sys
import time

from kf_agent.config import settings
from kf_agent.infra.observability import init_langfuse
from kf_agent.infra.prompts import get_prompt

DEMO_PROMPT = "kf-agent-system-demo"

V1 = """你是 AI 客服中心的专业坐席助手。
只依据提供的证据简洁、准确地回答客户问题。
如果证据不足，要明确说明，并主动提出转人工。
"""

V2 = """你是 AI 客服中心友好、专业的坐席助手。
始终使用客户所用的语言，只依据提供的证据简洁、准确地回答。
引用知识库片段时使用 [KB-<id>] 标记。
如果证据不足，要明确说明，并主动提出转人工。
不要编造订单号、价格或送达时间。
"""


def _client():
    init_langfuse()
    from kf_agent.infra import observability

    client = observability.client()
    if client is None:
        raise SystemExit(
            "Langfuse 未启用：请在 .env 配置 KF_AGENT_LANGFUSE_PUBLIC_KEY / SECRET_KEY"
        )
    return client


def link(name: str) -> str:
    return f"{settings.langfuse_host}/project/kf-agent/prompts?search={name}"


def show_versions(client, name: str) -> bool:
    """Print every version with its labels and commit message."""
    try:
        listed = client.api.prompts.list(name=name)
    except Exception as exc:  # noqa: BLE001
        print(f"  （读取失败：{exc}）")
        return False
    metas = [m for m in (listed.data or []) if m.name == name]
    if not metas or not metas[0].versions:
        print("  （还没有版本）")
        return False
    for version in sorted(metas[0].versions):
        try:
            item = client.api.prompts.get(name, version=version)
        except Exception as exc:  # noqa: BLE001
            print(f"  v{version}: （读取失败：{exc}）")
            continue
        labels = ", ".join(item.labels or []) or "-"
        tags = ", ".join(item.tags or []) or "-"
        message = getattr(item, "commit_message", None) or "-"
        print(
            f"  v{item.version:<3} labels=[{labels}] tags=[{tags}] "
            f"type={getattr(item, 'type', '-')} msg={message}"
        )
    print(f"  UI: {link(name)}")
    return True


def publish(client, version_text: str, labels: list[str], commit_message: str, tags=None):
    prompt = client.create_prompt(
        name=DEMO_PROMPT,
        prompt=version_text,
        type="text",
        labels=labels,
        tags=tags or [],
        config={"model": settings.default_model or "qwen3.5-plus", "temperature": 0.0},
        commit_message=commit_message,
    )
    print(f"  已发布 {DEMO_PROMPT} v{prompt.version} labels={labels}  «{commit_message}»")
    return prompt


def resolve(version_label: str | None = None, version: int | None = None) -> str:
    """Resolve like the agent does (label first, then explicit version)."""
    resolved = get_prompt(
        DEMO_PROMPT,
        label=version_label,
        version=version,
        fallback="__fallback__",
    )
    if resolved is None:
        return "<未解析到，使用内置 SYSTEM_PROMPT>"
    first_line = resolved.text.strip().splitlines()[0]
    return f"v{resolved.version} ({resolved.label or 'version'}) {first_line[:60]}…"


def emit_demo_trace(client, resolved) -> None:
    """One trace + generation linked to the resolved prompt version."""
    from langfuse import propagate_attributes

    with propagate_attributes(
        session_id="prompt-demo",
        tags=["prompt-management"],
        trace_name="prompt.demo",
    ):
        with client.start_as_current_observation(
            as_type="span", name="prompt.demo", input={"question": "订单到哪了？"}
        ) as root:
            with client.start_as_current_observation(
                as_type="generation",
                name="llm",
                model=settings.default_model or "qwen3.5-plus",
                input=[{"role": "system", "content": resolved.text[:200]}],
                prompt=resolved.raw,  # <- links the generation to this version
            ) as generation:
                time.sleep(0.05)
                generation.update(
                    output="您的订单已发货，预计明天送达。",
                    usage_details={"input": 120, "output": 18, "total": 138},
                )
            root.update(output={"reply": "您的订单已发货，预计明天送达。"})
    client.flush()
    print("  已写入示例 trace `prompt.demo`（含 1 条链接到该 prompt 版本的 generation）")


def main() -> int:
    global DEMO_PROMPT
    parser = argparse.ArgumentParser(description="Langfuse prompt versioning demo")
    parser.add_argument("--name", default=DEMO_PROMPT)
    parser.add_argument("--reset", action="store_true", help="delete the demo prompt first")
    parser.add_argument("--show", action="store_true", help="only print current versions")
    parser.add_argument("--trace", action="store_true", help="emit a trace linking the prompt")
    args = parser.parse_args()

    DEMO_PROMPT = args.name
    client = _client()

    print(f"Langfuse {settings.langfuse_host} · prompt={DEMO_PROMPT}")

    if args.show:
        show_versions(client, DEMO_PROMPT)
        return 0

    if args.reset:
        try:
            client.api.prompts.delete(DEMO_PROMPT)
            print("  已删除旧版本")
        except Exception as exc:  # noqa: BLE001
            status = getattr(exc, "status_code", None)
            if status == 404:
                print("  暂无可删除的旧版本")
            else:
                print(f"  （删除失败：{exc}）")

    print("\n[1] 发布 v1 并标为 production")
    publish(client, V1, ["production"], "初始版本：内置 SYSTEM_PROMPT")

    print("\n[2] 发布 v2 到 staging（production 仍指向 v1）")
    publish(client, V2, ["staging"], "加入语言一致性与引用要求")

    print("\n[3] 按线上标签解析")
    print(f"  production -> {resolve('production')}")
    print(f"  staging    -> {resolve('staging')}")

    print("\n[4] 晋升：把 production 移到 v2（无需重新发版）")
    client.update_prompt(name=DEMO_PROMPT, version=2, new_labels=["production", "staging"])
    print(f"  production -> {resolve('production')}")

    print("\n[5] 回滚：把 production 移回 v1")
    client.update_prompt(name=DEMO_PROMPT, version=1, new_labels=["production"])
    print(f"  production -> {resolve('production')}")
    print(f"  v2 保留 staging：{resolve('staging')}")

    print("\n[6] 全部版本")
    show_versions(client, DEMO_PROMPT)

    print("\n[7] 兜底：不存在的 prompt 不会抛错")
    missing = get_prompt("does-not-exist", label="production")
    print(f"  get_prompt(does-not-exist) -> {missing}")

    if args.trace:
        print("\n[8] 关联示例")
        resolved = get_prompt(DEMO_PROMPT, label="production")
        if resolved is not None:
            emit_demo_trace(client, resolved)

    print("\n完成。在 UI 里：")
    print(f"  Prompt 页：{link(DEMO_PROMPT)}")
    print("  可比较版本 diff、改 label、看 generation 上的 prompt 徽标。")
    print("接入 agent：KF_AGENT_LANGFUSE_PROMPT_NAME=" + DEMO_PROMPT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
