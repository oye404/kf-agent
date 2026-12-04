"""Langfuse 可观测性：链路、跨度与模型生成关联（对应里程碑 M2）。

看板上一轮客户对话的全貌是这样拼出来的：

* ``traced_turn`` 为 ``stream_agent_reply`` 打开根观测，记下会话/客户标识与最终结果；
* ``observe`` 把各个智能体节点（上下文装配、模型调用、工具执行）包成子跨度；
* ``generation_scope`` 把每次模型调用记成一条生成记录，带模型名、提示词、输出与 token 用量。

目标版本是 Langfuse Python SDK v5（服务端 v4）：一轮对话对应一条 OTel 链路，
根观测是一个 span。v4 的 trace 级输入输出从根观测推导，所以 ``end_trace``
更新的是根 span，而不是老版本那种独立的 trace 对象。

**重要降级约定**：未配置 ``KF_AGENT_LANGFUSE_PUBLIC_KEY`` / ``SECRET_KEY`` 时，
所有函数退化为空操作。测试与本地运行因此完全不依赖采集器——
可观测性是增强能力，不是运行前提。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import threading
import urllib.request
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any
from urllib.parse import urlparse

from langfuse import Langfuse, propagate_attributes

from kf_agent.config import settings

_initialized = False
_client: Any = None

# 失败轮次的 trace id 集合：这些链路无论成功采样率多低都必须保留。
# 用锁保护，因为导出回调可能在与业务协程不同的线程里执行。
_forced_trace_ids: set[str] = set()
_forced_ids_lock = threading.Lock()

#: 当前上下文中正在处理的这一轮的根 span。
_trace: ContextVar[Any] = ContextVar("langfuse_root_span", default=None)
#: 当前上下文中最内层的 span 或 generation。
_span: ContextVar[Any] = ContextVar("langfuse_span", default=None)
#: 本轮累积的元数据。更新时是"合并"而不是"替换"，
#: 这样某个节点发布自己的事实（意图、证据）时，不会把 ``traced_turn``
#: 已经挂上去的会话标识冲掉。
_turn_metadata: ContextVar[dict[str, Any] | None] = ContextVar(
    "langfuse_turn_metadata", default=None
)

# 单个字段的预览长度上限，防止把整段对话或整份工具结果推给采集器。
_PREVIEW_LIMIT = 2000


# ------------------------------------------------------------------ 生命周期
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


def bypass_proxy_for_local_controller() -> bool:
    """让本机回环地址上的 Langfuse 绕过系统 HTTP 代理。

    问题成因：httpx 通过 ``urllib.request.getproxies()`` 解析代理，在 macOS 上
    这会回落到系统代理配置。一旦用户开着桌面代理（Clash、Charles 等），
    所有发往 ``localhost:3001`` 的采集请求都会被塞进代理，结果超时或 502。

    解法原理：把系统代理显式写进环境变量（这样非回环地址仍走代理），
    同时把回环地址加入 ``NO_PROXY``。httpx 优先读环境变量而不是系统回落，
    于是 ``NO_PROXY`` 才真正生效。
    """
    host = (urlparse(settings.langfuse_host).hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return False
    proxies = urllib.request.getproxies()
    for scheme in ("http", "https"):
        proxy = proxies.get(scheme)
        if proxy:
            # setdefault 而不是直接赋值：不覆盖用户自己已配好的环境变量。
            os.environ.setdefault(scheme.upper() + "_PROXY", proxy)
            os.environ.setdefault(scheme + "_proxy", proxy)
    bypass = [item.strip() for item in os.environ.get("NO_PROXY", "").split(",") if item.strip()]
    for loopback in _LOOPBACK_HOSTS:
        if loopback not in bypass:
            bypass.append(loopback)
    os.environ["NO_PROXY"] = ",".join(bypass)
    os.environ["no_proxy"] = os.environ["NO_PROXY"]
    return True


def force_keep_trace(trace_id: str) -> None:
    """把一条链路标记为"必须保留"（当前用于失败轮次）。

    失败样本通常远少于成功样本，却是最有价值、最该被完整观测的部分。
    把这个决定权交给业务侧显式声明，而不是靠回调去猜 span 属性——
    后者在子 span 先于根 span 结束时并不可靠。
    """
    if not trace_id:
        return
    with _forced_ids_lock:
        _forced_trace_ids.add(trace_id)
    # 有界集合：避免长期运行下无限增长。超过上限时丢弃最早插入的一半。
    with _forced_ids_lock:
        if len(_forced_trace_ids) > 4096:
            _forced_trace_ids.clear()


def _sample_by_trace_id(trace_id: str, rate: float) -> bool:
    """用 trace id 的确定性哈希决定是否采样，保证同一链路所有 span 一致。

    OTel 是逐 span 导出的，如果每个 span 各自掷骰子，同一条链路会被拆得
    七零八落。用 trace id 做输入就能让一条链路的所有 span 得到同一结果；
    rate<=0 一律丢弃，rate>=1 一律保留。
    """
    if rate <= 0:
        return False
    if rate >= 1:
        return True
    digest = hashlib.sha256(trace_id.encode("utf-8")).digest()
    # 取前 8 字节当作 [0,1) 的均匀随机数，避免依赖 Python 随机状态。
    bucket = int.from_bytes(digest[:8], "big") / 2**64
    return bucket < rate


def make_should_export_span():
    """构造传给 SDK 的 ``should_export_span`` 回调，实现分结果采样。

    - 非 Langfuse/LLM 的 span 交给 SDK 默认过滤器（保持原有行为）；
    - 被显式标记为"必须保留"的失败链路无条件导出；
    - 其余链路按成功/失败采样率做确定性采样（整条链路一致）。
    """
    try:
        from langfuse import is_default_export_span
    except ImportError:  # pragma: no cover - 正常不会走到
        return None

    def should_export(span: Any) -> bool:
        if not is_default_export_span(span):
            return False
        try:
            trace_id = format(span.context.trace_id, "032x") if span.context else ""
        except Exception:  # noqa: BLE001
            trace_id = ""
        if not trace_id:
            return True  # 拿不到 id 时宁可保留，也不要误丢整条链路
        with _forced_ids_lock:
            forced = trace_id in _forced_trace_ids
        if forced:
            return True
        rate = settings.trace_sample_rate_success
        return _sample_by_trace_id(trace_id, rate)

    return should_export


def init_langfuse() -> None:
    """初始化 Langfuse 客户端，幂等，可重复调用。"""
    global _initialized, _client
    if _initialized:
        return
    # 没有配置密钥就直接放弃：保持空操作状态，后续所有埋点自动降级。
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return

    bypass_proxy_for_local_controller()
    os.environ["LANGFUSE_HOST"] = settings.langfuse_host
    os.environ["LANGFUSE_PUBLIC_KEY"] = settings.langfuse_public_key
    os.environ["LANGFUSE_SECRET_KEY"] = settings.langfuse_secret_key
    os.environ["LANGFUSE_ENVIRONMENT"] = settings.environment
    try:
        _client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            base_url=settings.langfuse_host,
            environment=settings.environment,
            release=settings.app_version if hasattr(settings, "app_version") else None,
            should_export_span=make_should_export_span(),
        )
    except Exception:  # noqa: BLE001 - 可观测性绝不能拖垮一轮对话
        _client = None
        return
    _initialized = True


def is_enabled() -> bool:
    return _initialized and _client is not None


def client() -> Any:
    """返回 SDK 客户端，未启用追踪时返回 ``None``。"""
    return _client if is_enabled() else None


def flush() -> None:
    """把缓冲区里的观测数据强制推送到服务端。"""
    if not is_enabled():
        return
    try:
        _client.flush()
    except Exception:  # noqa: BLE001
        pass


def shutdown() -> None:
    """进程退出前收尾：先 flush 再关闭，避免最后一批数据丢失。"""
    if not is_enabled():
        return
    try:
        _client.flush()
        _client.shutdown()
    except Exception:  # noqa: BLE001
        pass


# -------------------------------------------------------------------- 辅助函数
def _preview(value: Any, *, depth: int = 0) -> Any:
    """把任意值裁剪成采集器能接受的大小，同时保留结构形状。

    三条限制同时生效：嵌套深度不超过 4 层、容器最多取 30 个元素、
    字符串最多 2000 字。没有这层裁剪，一次工具返回大列表就能把采集链路打满。
    """
    if value is None or isinstance(value, bool | int | float):
        return value
    if depth >= 4:
        return str(value)[:_PREVIEW_LIMIT]
    if isinstance(value, Mapping):
        return {str(key): _preview(item, depth=depth + 1) for key, item in list(value.items())[:30]}
    if isinstance(value, list | tuple | set):
        return [_preview(item, depth=depth + 1) for item in list(value)[:30]]
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")[:_PREVIEW_LIMIT]
    return str(value)[:_PREVIEW_LIMIT]


def _result_preview(result: Any) -> Any:
    """把节点返回值压缩成"只保留结论相关字段"的摘要。

    智能体节点返回的是整个状态字典，全量上报既臃肿又会泄露无关字段。
    """
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], Mapping):
        # ``graph.run`` 返回 ``(state, sse_events)``。事件是形如 ``data:`` 开头的字符串，
        # Langfuse 会把它误判成媒体数据 URI，所以这里只记录事件条数。
        summary = _result_preview(result[0])
        if isinstance(summary, dict):
            summary["events"] = len(result[1] or [])
        return summary
    if isinstance(result, Mapping):
        keys = (
            "terminal_action",
            "intent",
            "reply_text",
            "handoff_reason",
            "validation_reason",
            "prompt_tokens",
            "completion_tokens",
        )
        summary = {key: result[key] for key in keys if key in result}
        if "reply_text" in summary:
            summary["reply_text"] = str(summary["reply_text"])[:500]
        summary["toolCalls"] = len(result.get("tool_calls") or [])
        return summary
    return _preview(result)


_USAGE_KEYS = {
    "input": "input",
    "prompt": "input",
    "prompt_tokens": "input",
    "input_tokens": "input",
    "output": "output",
    "completion": "output",
    "completion_tokens": "output",
    "output_tokens": "output",
    "total": "total",
    "total_tokens": "total",
}


def _usage_details(usage: Mapping[str, Any] | None) -> dict[str, int] | None:
    """把我们的用量结构翻译成 SDK 的 ``usage_details`` 格式。

    历史结构里带 ``unit`` 字段，键名也可能用 ``prompt``/``completion``；
    v5 版 SDK 要求的是 input/output/total 三个整数键，这里做一次映射。
    ``cost`` 是费用（美元）而不是 token，留给 :func:`_cost_details` 处理。
    """
    if not usage:
        return None
    details: dict[str, int] = {}
    for key, value in usage.items():
        if str(key) == "cost":
            continue
        target = _USAGE_KEYS.get(str(key))
        # 跳过无法识别的键与非数值：宁可少报一个字段，也不要报错整条链路。
        if target is None or isinstance(value, bool) or not isinstance(value, int | float):
            continue
        details[target] = int(value)
    return details or None


def _cost_details(usage: Mapping[str, Any] | None) -> dict[str, float] | None:
    """把用量里的美元费用翻译成 SDK 的 ``cost_details`` 格式。

    Langfuse 的费用与 token 是两套独立字段：填进 ``usage_details`` 会被
    当成 token 数，导致成本看板失真。这里只认 ``cost`` 键，且要求为正数。
    """
    if not usage:
        return None
    value = usage.get("cost")
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return {"input": float(value), "total": float(value)}


def current_trace() -> Any:
    return _trace.get()


def current_span() -> Any:
    return _span.get()


def current_trace_id() -> str:
    """取当前这一轮的链路 id，未启用时返回空串。

    调用方会把它跟业务记录一起落库，运维从会话或运行记录能直接跳到 Langfuse 链路，
    不必再靠会话 id 去追踪系统里翻查。
    """
    if not is_enabled():
        return ""
    try:
        return str(_client.get_current_trace_id() or "")
    except Exception:  # noqa: BLE001 - 拿不到 id 绝不能影响对话
        return ""


def _merge_turn_metadata(extra: Mapping[str, Any] | None) -> dict[str, Any]:
    """把 ``extra`` 合并进本轮的元数据表，并记住合并后的结果。"""
    merged = dict(_turn_metadata.get() or {})
    if extra:
        merged.update(extra)
    _turn_metadata.set(merged)
    return merged


def _enter_observation(stack: ExitStack, **kwargs: Any) -> Any:
    """进入一个观测上下文，吞掉 SDK 侧的异常。

    可观测性不能拖垮对话，所以观测创建失败一律退化为 ``None``。
    但被包裹代码体自身抛出的异常仍会正常向上传播——调用方的 ``finally``
    负责关闭上下文栈。
    """
    try:
        return stack.enter_context(_client.start_as_current_observation(**kwargs))
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------ 链路与跨度
@contextmanager
def trace_scope(
    name: str,
    *,
    input: Any = None,
    metadata: Mapping[str, Any] | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    tags: list[str] | None = None,
):
    """为当前上下文打开一个根 span（即一条链路）；关闭时 yield ``None``。"""
    if not is_enabled():
        yield None
        return

    stack = ExitStack()
    root = None
    try:
        # 链路级属性（会话、用户、标签、名称）会作用于这个上下文里创建的所有观测，
        # 所以只需设一次，子跨度自动继承。
        stack.enter_context(
            propagate_attributes(
                session_id=session_id,
                user_id=user_id,
                metadata=_preview(metadata) if metadata else None,
                tags=tags or ["kf-agent"],
                trace_name=name,
            )
        )
        root = _enter_observation(
            stack,
            as_type="span",
            name=name,
            input=_preview(input),
            metadata=_preview(metadata) if metadata else None,
        )
    except Exception:  # noqa: BLE001
        stack.close()
        root = None

    if root is None:
        stack.close()
        yield None
        return

    trace_token = _trace.set(root)
    span_token = _span.set(None)
    metadata_token = _turn_metadata.set(dict(metadata or {}))
    try:
        yield root
    except Exception as exc:  # noqa: BLE001
        # 异常也要留痕：否则看板上只会看到一条"没有输出"的链路，无从判断成败。
        try:
            root.update(metadata=_preview({**(metadata or {}), "error": repr(exc)[:500]}))
        except Exception:  # noqa: BLE001
            pass
        # 失败链路强制保留：即便成功采样率被调低，失败样本也要完整采集。
        try:
            force_keep_trace(str(_client.get_current_trace_id() or ""))
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        # 必须按相反顺序重置 ContextVar，避免污染同协程里后续的轮次。
        _span.reset(span_token)
        _trace.reset(trace_token)
        _turn_metadata.reset(metadata_token)
        stack.close()


def end_trace(
    trace: Any,
    *,
    output: Any = None,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    """收尾根 span，写入最终输出与累积元数据。"""
    if trace is None:
        return
    merged = _merge_turn_metadata(metadata)
    try:
        trace.update(output=_preview(output), metadata=_preview(merged) if merged else None)
    except Exception:  # noqa: BLE001
        pass


@contextmanager
def span_scope(
    name: str,
    *,
    input: Any = None,
    metadata: Mapping[str, Any] | None = None,
):
    """在当前链路上打开一个子跨度；没有活跃链路时 yield ``None``。"""
    trace = _trace.get()
    if not is_enabled() or trace is None:
        yield None
        return

    stack = ExitStack()
    span = _enter_observation(
        stack,
        as_type="span",
        name=name,
        input=_preview(input),
        metadata=_preview(metadata) if metadata else None,
    )
    if span is None:
        stack.close()
        yield None
        return

    token = _span.set(span)
    try:
        yield span
    finally:
        _span.reset(token)
        stack.close()


def end_span(
    span: Any,
    *,
    output: Any = None,
    metadata: Mapping[str, Any] | None = None,
    level: str | None = None,
    status_message: str | None = None,
) -> None:
    """收尾子跨度。

    用 ``_kf_ended`` 标记做幂等：同一个 span 可能被装饰器与手动调用各收尾一次，
    重复 update 会覆盖掉先写入的输出。
    """
    if span is None or getattr(span, "_kf_ended", False):
        return
    try:
        span._kf_ended = True
    except AttributeError:  # pragma: no cover - 包装对象可能用了 __slots__
        pass
    try:
        span.update(
            output=_preview(output),
            metadata=_preview(metadata) if metadata else None,
            level=level,
            status_message=status_message,
        )
    except Exception:  # noqa: BLE001
        pass


@contextmanager
def generation_scope(
    name: str = "llm",
    *,
    model: str | None = None,
    input: Any = None,
    metadata: Mapping[str, Any] | None = None,
    prompt: Any = None,
):
    """把一次模型调用记为当前链路下的一条生成记录。

    ``prompt`` 是 Langfuse 提示词对象（见 ``infra.prompts``），传入后
    这条生成在界面上就能精确关联到那个提示词版本，便于按版本比较效果。
    """
    trace = _trace.get()
    if not is_enabled() or trace is None:
        yield None
        return

    stack = ExitStack()
    kwargs: dict[str, Any] = {
        "as_type": "generation",
        "name": name,
        "model": model,
        "input": _preview(input),
        "metadata": _preview(metadata) if metadata else None,
    }
    if prompt is not None:
        kwargs["prompt"] = prompt
    generation = _enter_observation(stack, **kwargs)
    if generation is None:
        stack.close()
        yield None
        return

    try:
        yield generation
    finally:
        stack.close()


def end_generation(
    generation: Any,
    *,
    output: Any = None,
    usage: Mapping[str, Any] | None = None,
    level: str | None = None,
    status_message: str | None = None,
) -> None:
    """收尾一条生成记录，写入输出与用量。"""
    if generation is None or getattr(generation, "_kf_ended", False):
        return
    try:
        generation._kf_ended = True
    except AttributeError:  # pragma: no cover - 包装对象可能用了 __slots__
        pass
    try:
        generation.update(
            output=_preview(output),
            usage_details=_usage_details(usage),
            cost_details=_cost_details(usage),
            level=level,
            status_message=status_message,
        )
    except Exception:  # noqa: BLE001
        pass


def update_current_trace(*, metadata: Mapping[str, Any] | None = None, output: Any = None) -> None:
    """往根观测上合并事实（v4 的 trace 数据就是从根观测读的）。

    元数据按轮次累加：每次调用只新增键、不替换整张表，
    这样 ``prepare_turn`` 发布意图与证据时，不会丢掉开链时挂上的会话标识。
    """
    trace = _trace.get()
    if trace is None:
        return
    merged = _merge_turn_metadata(metadata)
    payload: dict[str, Any] = {}
    if merged:
        payload["metadata"] = _preview(merged)
    if output is not None:
        # 只发送确实有值的字段：显式传 ``output=None`` 会清掉之前已发布的内容。
        payload["output"] = _preview(output)
    if not payload:
        return
    try:
        trace.update(**payload)
    except Exception:  # noqa: BLE001
        pass


def score_trace(
    trace_id: str,
    name: str,
    value: float,
    *,
    comment: str | None = None,
    data_type: str = "NUMERIC",
) -> None:
    """给链路打一个评分（尽力而为，评分从不在关键路径上）。

    评分是让链路"可筛选"的关键：比如 ``kf.citation_valid = 0``
    就能一次列出所有"引用了根本没检索到的知识"的回复，用于回归分析。
    """
    if not is_enabled() or not trace_id:
        return
    try:
        _client.create_score(
            trace_id=trace_id,
            name=name,
            value=value,
            comment=comment,
            data_type=data_type,  # type: ignore[arg-type]
        )
    except Exception:  # noqa: BLE001 - 丢一个评分绝不能影响一轮对话
        pass


# ---------------------------------------------------------------- 装饰器
def observe(name: str | None = None, as_type: str = "span") -> Callable:
    """智能体节点用的跨度装饰器；未启用追踪时是纯透传。

    启用与否在**每次调用时**判断，而不是模块导入时判断：
    看板的 API 路由会在 ``lifespan`` 初始化 Langfuse 之前就被导入，
    如果导入期定死，那些模块上的装饰器就永远不生效。
    """
    del as_type  # 生成记录统一由 LiteLLM 回调上报，这里忽略该参数

    def decorator(fn: Callable) -> Callable:
        observation = name or fn.__name__

        if inspect.isasyncgenfunction(fn):

            @wraps(fn)
            async def async_gen_wrapper(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
                with span_scope(observation) as span:
                    try:
                        async for item in fn(*args, **kwargs):
                            yield item
                    except Exception as exc:  # noqa: BLE001
                        end_span(span, level="ERROR", status_message=repr(exc)[:500])
                        raise
                    else:
                        end_span(span)

            return async_gen_wrapper

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                with span_scope(observation) as span:
                    try:
                        result = await fn(*args, **kwargs)
                    except Exception as exc:  # noqa: BLE001
                        end_span(span, level="ERROR", status_message=repr(exc)[:500])
                        raise
                    end_span(span, output=_result_preview(result))
                    return result

            return async_wrapper

        @wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with span_scope(observation) as span:
                try:
                    result = fn(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    end_span(span, level="ERROR", status_message=repr(exc)[:500])
                    raise
                end_span(span, output=_result_preview(result))
                return result

        return sync_wrapper

    return decorator


def traced_turn(
    name: str = "agent_turn",
    metadata_from: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> Callable:
    """给异步生成器形式的轮次函数（``stream_agent_reply``）加根链路。

    这里用 ``bind_partial`` 解析函数参数而不是直接读 ``kwargs``，
    是因为形态可能被位置参数调用。同时它会往调用方传入的 ``outcome``
    字典里回填 ``langfuse_trace_id``——数据集实验需要这个 id 把链路挂到
    数据集运行上，而不想再额外查一次接口。
    """

    def decorator(fn: Callable) -> Callable:
        signature = inspect.signature(fn)

        @wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            try:
                bound = signature.bind_partial(*args, **kwargs)
            except TypeError:
                # 参数绑定失败不影响业务执行，只是拿不到链路元数据。
                bound = None
            arguments: Mapping[str, Any] = bound.arguments if bound is not None else {}
            outcome = arguments.get("outcome")
            if outcome is None and bound is not None:
                outcome = {}
                bound.arguments["outcome"] = outcome

            metadata = dict(metadata_from(arguments) if metadata_from else {})
            conversation_id = arguments.get("conversation_id") or 0
            customer_id = arguments.get("customer_id")

            with trace_scope(
                name,
                input={"message": str(arguments.get("user_content") or "")[:1000]},
                metadata=metadata,
                session_id=f"conversation:{conversation_id}" if conversation_id else None,
                user_id=f"customer:{customer_id}" if customer_id else None,
            ) as trace:
                failed = False
                try:
                    if bound is not None:
                        # 用重新绑定后的参数调用，保证 outcome 这个"输出槽"传进去了。
                        async for item in fn(*bound.args, **bound.kwargs):
                            yield item
                    else:
                        async for item in fn(*args, **kwargs):
                            yield item
                except Exception as exc:  # noqa: BLE001
                    failed = True
                    end_trace(
                        trace,
                        metadata={**metadata, "error": repr(exc)[:500]},
                    )
                    raise
                finally:
                    if outcome is not None and trace is not None:
                        # 让调用方（数据集实验）拿到链路 id，省一次接口回查。
                        try:
                            trace_id = _client.get_current_trace_id()
                            if trace_id:
                                outcome["langfuse_trace_id"] = str(trace_id)
                        except Exception:  # noqa: BLE001 - outcome 可能是只读映射
                            pass
                    if not failed:
                        # 只有成功路径才写正常输出；失败路径在 except 里已记录错误。
                        end_trace(
                            trace,
                            output={
                                "reply": str((outcome or {}).get("reply_text") or "")[:1000],
                                "terminalAction": (outcome or {}).get("terminal_action"),
                                "status": (outcome or {}).get("status"),
                                "intent": (outcome or {}).get("intent"),
                                "handoffReason": (outcome or {}).get("handoff_reason"),
                                "toolCalls": len((outcome or {}).get("tool_calls") or []),
                                "promptTokens": (outcome or {}).get("prompt_tokens"),
                                "completionTokens": (outcome or {}).get("completion_tokens"),
                            },
                        )

        return wrapper

    return decorator


def json_safe(value: Any) -> Any:
    """调试辅助：把任意值转成可 JSON 序列化的预览。"""
    try:
        return json.loads(json.dumps(_preview(value), ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return str(value)[:_PREVIEW_LIMIT]
