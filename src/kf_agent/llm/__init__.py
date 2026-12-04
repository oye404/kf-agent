"""模型调用网关，基于 LiteLLM 封装（对应里程碑 M2）。

把 OpenAI / Anthropic / 通义千问 / DeepSeek / Ollama 等各家接口统一到一层，
对外提供：同步与异步调用、流式输出、结构化输出（Pydantic 校验）、
自动上报 Langfuse、以及单次调用的成本核算。

这是全项目唯一的模型调用出口。**业务代码不许直接 import litellm**——
只有守住这一个收口点，才有可能统一做限流、成本控制、可观测性和模型切换。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel

from kf_agent.config import settings
from kf_agent.infra.observability import end_generation, generation_scope

T = TypeVar("T", bound=BaseModel)

# 配置里没指定模型时的兜底值（单元测试依赖这个默认值）。
DEFAULT_MODEL = "gpt-4o-mini"


def resolve_model(model: str | None = None) -> str:
    """决定本次调用用哪个模型：显式传入优先，其次是配置的默认模型。"""
    if model:
        return model
    # 使用配置的默认模型（例如走代理的 qwen3.5-plus）。
    return settings.default_model or DEFAULT_MODEL


def api_params() -> dict[str, Any]:
    """自建 OpenAI 兼容代理时需要额外附加的参数。"""
    params: dict[str, Any] = {}
    if settings.openai_api_base:
        # 配了自定义 base_url 就走 OpenAI 兼容处理器，否则 LiteLLM 会按模型名
        # 猜厂商、拼官方域名，请求直接打不出去。
        params["api_base"] = settings.openai_api_base
        if settings.openai_api_key:
            params["api_key"] = settings.openai_api_key
    return params


def litellm_model(model: str) -> str:
    """使用自定义端点时给模型名补 ``openai/`` 前缀，强制 LiteLLM 走兼容路由。"""
    if settings.openai_api_base and not model.startswith("openai/"):
        return f"openai/{model}"
    return model


def _usage_metadata(usage: LLMUsage) -> dict[str, Any] | None:
    """把用量对象转成 Langfuse 需要的数据格式。

    ``cost`` 是本项目约定给 ``end_generation`` 的扩展键：token 计入
    ``usage_details``，美元费用单独计入 ``cost_details``。两者在 SDK 里
    是两套字段，不能混在 usage_details 里否则会被当成 token 数。
    """
    if not usage.total_tokens:
        return None
    return {
        "input": usage.prompt_tokens,
        "output": usage.completion_tokens,
        "total": usage.total_tokens,
        "unit": "TOKENS",
        "cost": usage.cost_usd,
    }


@dataclass
class LLMUsage:
    """单次调用的 token 与费用记录。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""

    def accumulate(self, other: LLMUsage) -> None:
        """把另一次调用的用量累加进来（多步 ReAct 循环需要逐轮汇总）。"""
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.cost_usd += other.cost_usd


@dataclass
class LLMResponse:
    """各家返回结果归一化后的统一结构。"""

    content: str
    usage: LLMUsage = field(default_factory=LLMUsage)
    model: str = ""
    finish_reason: str = "stop"
    raw: Any = None                                        # 厂商原始响应，排查问题用
    tool_calls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


def _extract_tool_calls(message: Any) -> list[dict[str, Any]]:
    """把厂商返回的工具调用统一成普通字典。

    各家的返回既可能是对象也可能是字典（LiteLLM 会随版本变化），
    这里两种形态都兼容，避免升级依赖时整条链路断掉。
    """
    raw = getattr(message, "tool_calls", None)
    if raw is None and isinstance(message, dict):
        raw = message.get("tool_calls")
    calls: list[dict[str, Any]] = []
    for idx, call in enumerate(raw or []):
        fn = getattr(call, "function", None)
        if fn is None and isinstance(call, dict):
            fn = call.get("function", {})
        name = getattr(fn, "name", None) or (
            fn.get("name") if isinstance(fn, dict) else ""
        )
        arguments = getattr(fn, "arguments", None)
        if arguments is None and isinstance(fn, dict):
            arguments = fn.get("arguments", "{}")
        call_id = getattr(call, "id", None) or (
            call.get("id") if isinstance(call, dict) else None
        )
        if not name:
            # 没有函数名的调用无法路由，直接丢弃而不是抛错。
            continue
        calls.append(
            {
                # 厂商没给 id 时补一个局部位次 id；后续 tool 消息要靠它对上号。
                "id": call_id or f"call_{idx}",
                "name": name,
                "arguments": arguments if isinstance(arguments, str) else json.dumps(
                    arguments or {}, ensure_ascii=False
                ),
            }
        )
    return calls


def _extract_usage(response: Any, model: str) -> LLMUsage:
    """从响应里抽 token 用量与费用，抽不到就自行估算。"""
    usage = LLMUsage(model=model)
    raw_usage = getattr(response, "usage", None)
    if raw_usage is None and isinstance(response, dict):
        raw_usage = response.get("usage")
    if raw_usage:
        prompt = getattr(raw_usage, "prompt_tokens", None) or (
            raw_usage.get("prompt_tokens", 0) if isinstance(raw_usage, dict) else 0
        )
        completion = getattr(raw_usage, "completion_tokens", None) or (
            raw_usage.get("completion_tokens", 0) if isinstance(raw_usage, dict) else 0
        )
        usage.prompt_tokens = prompt or 0
        usage.completion_tokens = completion or 0
        usage.total_tokens = usage.prompt_tokens + usage.completion_tokens
    # 费用优先取 LiteLLM 自己算好的值，取不到再按价目表估算。
    hidden = getattr(response, "_hidden_params", None)
    if hidden and isinstance(hidden, dict):
        usage.cost_usd = float(hidden.get("response_cost") or 0.0)
    if usage.cost_usd == 0.0:
        usage.cost_usd = estimate_cost(model, usage.prompt_tokens, usage.completion_tokens)
    return usage


# 粗略价目表（美元 / 百万 token），格式为（输入价, 输出价）。
# 仅在 LiteLLM 未返回实际费用时兜底使用，真实计费以厂商账单为准。
_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.5, 10.0),
    "claude-3-5-haiku": (0.8, 4.0),
    "qwen-turbo": (0.3, 0.6),
    "qwen-plus": (1.2, 2.5),
    "deepseek-chat": (1.0, 2.0),
}


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """按价目表估算费用。查不到模型时返回 0，不阻断主流程。"""
    base = model.split("/")[-1]
    price = _PRICES.get(base)
    if not price:
        # 模型名可能带日期或版本后缀，退化为子串匹配。
        for key, val in _PRICES.items():
            if key in base:
                price = val
                break
    if not price:
        return 0.0
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000


class LLMGateway:
    """模型网关。构造函数接受可注入的客户端，便于单元测试塞入假实现。"""

    def __init__(self, client: Any = None) -> None:
        self._client = client  # 单元测试注入假客户端用

    def _litellm(self) -> Any:
        # 延迟导入 litellm：未配置模型密钥的环境（如纯 DB 单测）不必装这个重依赖。
        if self._client is not None:
            return self._client
        import litellm

        return litellm

    async def acomplete(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        prompt: Any = None,
        **kwargs: Any,
    ) -> LLMResponse:
        """异步对话补全（非流式）。

        ``prompt`` 是可选的 Langfuse 提示词对象，传入后能把本次生成
        关联到具体的提示词版本，便于按版本对比效果。
        """
        resolved = resolve_model(model)
        client = self._litellm()
        params: dict[str, Any] = {
            "model": litellm_model(resolved),
            "messages": messages,
            "temperature": temperature,
            **api_params(),
            **kwargs,
        }
        if max_tokens:
            params["max_tokens"] = max_tokens
        # 整个调用包在一个 generation 观测单元里：成功记录输出与用量，
        # 失败记录错误级别——异常仍向上抛，由调用方决定怎么处理，网关不吞错。
        with generation_scope("llm", model=resolved, input=messages, prompt=prompt) as generation:
            try:
                response = await client.acompletion(**params)
            except Exception as exc:  # noqa: BLE001 —— 观测层负责记录，是否吞掉由调用方决定
                end_generation(generation, level="ERROR", status_message=repr(exc)[:500])
                raise
            message = response.choices[0].message
            content = message.content or ""
            result = LLMResponse(
                content=content,
                usage=_extract_usage(response, resolved),
                model=resolved,
                finish_reason=getattr(response.choices[0], "finish_reason", "stop") or "stop",
                raw=response,
                tool_calls=_extract_tool_calls(message),
            )
            end_generation(
                generation,
                output=result.content,
                usage=_usage_metadata(result.usage),
            )
            return result

    async def astream(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        prompt: Any = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """异步流式输出，逐段 yield 文本增量。

        边收边收集一份完整文本，流结束后一次性上报观测——
        Langfuse 的 generation 需要完整输出才能做质量评估。
        """
        resolved = resolve_model(model)
        client = self._litellm()
        params: dict[str, Any] = {
            "model": litellm_model(resolved),
            "messages": messages,
            "temperature": temperature,
            "stream": True,
            **api_params(),
            **kwargs,
        }
        if max_tokens:
            params["max_tokens"] = max_tokens
        collected: list[str] = []
        with generation_scope(
            "llm", model=resolved, input=messages, prompt=prompt
        ) as generation:
            try:
                response = await client.acompletion(**params)
                async for chunk in response:
                    try:
                        delta = chunk.choices[0].delta.content
                    except (AttributeError, IndexError):
                        # 部分厂商会在流末尾发一条不带 choices 的统计帧，跳过即可。
                        delta = None
                    if delta:
                        collected.append(delta)
                        yield delta
            except Exception as exc:  # noqa: BLE001 —— 观测层负责记录，是否吞掉由调用方决定
                end_generation(generation, level="ERROR", status_message=repr(exc)[:500])
                raise
            end_generation(generation, output="".join(collected))

    async def astructured(
        self,
        messages: list[dict[str, str]],
        schema: type[T],
        model: str | None = None,
        temperature: float = 0.0,
        prompt: Any = None,
        **kwargs: Any,
    ) -> T:
        """按 Pydantic 模型拿结构化输出（对应 response_format）。

        这里藏着一处实战妥协：自建 OpenAI 兼容代理大多不支持严格的
        ``json_schema`` 模式，只支持 ``json_object``，并且要求消息里出现
        "json" 字样。所以走代理时会额外插一条说明消息，并在解析阶段
        对返回文本做多轮容错（剥代码块、截取花括号区间）。
        """
        resolved = resolve_model(model)
        client = self._litellm()
        is_proxy = bool(settings.openai_api_base)

        call_messages = list(messages)
        response_format: Any = schema
        if is_proxy:
            # 兼容代理的硬要求：json_object 模式下消息里必须出现 "json" 这个词。
            call_messages.insert(
                0,
                {
                    "role": "system",
                    "content": (
                        "Respond with a single valid JSON object matching this schema: "
                        f"{schema.model_json_schema()}. Output only JSON, no prose."
                    ),
                },
            )
            response_format = {"type": "json_object"}

        params: dict[str, Any] = {
            "model": litellm_model(resolved),
            "messages": call_messages,
            "temperature": temperature,
            "response_format": response_format,
            **api_params(),
            **kwargs,
        }
        with generation_scope(
            "llm", model=resolved, input=call_messages, prompt=prompt
        ) as generation:
            try:
                response = await client.acompletion(**params)
                content = response.choices[0].message.content
                if isinstance(content, schema):
                    parsed = content
                elif isinstance(content, dict):
                    parsed = schema.model_validate(content)
                else:
                    # 容错解析委托给 LangChain 官方输出解析器：它内部已处理
                    # markdown 代码围栏剥离、JSON 前缀/后缀剥离、花括号区间
                    # 截取等清理，正是此前手写逻辑所做的事情。用官方实现
                    # 替换自研清洗，既减少维护面，又保证与生态行为一致。
                    parsed = self._parse_structured(str(content or ""), schema)
            except Exception as exc:  # noqa: BLE001 —— 观测层负责记录，是否吞掉由调用方决定
                end_generation(generation, level="ERROR", status_message=repr(exc)[:500])
                raise
            end_generation(
                generation,
                output=parsed.model_dump(),
                usage=_usage_metadata(_extract_usage(response, resolved)),
            )
            return parsed

    @staticmethod
    def _parse_structured(text: str, schema: type[T]) -> T:
        """把模型返回的脏文本解析成 ``schema`` 实例。

        优先用 LangChain 官方 ``PydanticOutputParser``（内部已处理 markdown
        围栏、前后缀废话、花括号区间截取等清理）；若官方解析器因模型
        输出过于自由而失败，再退回一次"只取首个 {...} 区间"的最小兜底，
        保证与历史行为一致、不轻易因格式漂移而抛错。
        """
        from langchain_core.output_parsers import PydanticOutputParser

        parser = PydanticOutputParser(pydantic_object=schema)
        try:
            return parser.parse(text)
        except Exception:
            # 兜底：极少数模型会在 JSON 外再夹带大量自然语言，官方解析器
            # 的剥离规则可能仍解析不出，此时退回截取首个花括号区间。
            start, end = text.find("{"), text.rfind("}")
            if start != -1 and end != -1:
                text = text[start : end + 1]
            return schema.model_validate(json.loads(text))

    def is_configured(self) -> bool:
        """是否配置了任意一个真实厂商密钥。

        返回 False 时上层会切换到确定性桩回复，让本地开发与 CI 不依赖外部服务。
        """
        return any(
            [
                settings.openai_api_key,
                settings.anthropic_api_key,
                settings.dashscope_api_key,
                settings.deepseek_api_key,
            ]
        )


# 模块级默认网关实例，业务代码直接复用这一个即可。
gateway = LLMGateway()
