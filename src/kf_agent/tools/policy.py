"""策略守卫——工具治理的第二层（对应 SPEC 10 第 2 节）。

每次调用前回答四个问题：
1. 这个工具在该组织里到底能不能用？（允许/禁止清单）
2. 需不需要人工确认？（风险等级 + 组织额外要求）
3. 是不是已经超出调用频率了？（限流）
4. 这次调用是不是之前执行过的重放？（幂等缓存）

命中幂等缓存时直接返回上次结果，保证"重试一次写操作"永远不会真的写两次
（需求 P-16）——这在网络抖动、上游重试、SSE 断线重连的场景下是必需的。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

from kf_agent.tools.registry import RiskLevel, ToolSpec


@dataclass
class RiskAssessment:
    """单次调用的风险评估结论。"""

    level: RiskLevel                    # 工具声明的风险等级
    requires_confirmation: bool         # 是否需要人工确认
    confirmation_prompt: str | None = None
    rate_limit_exceeded: bool = False   # 是否已超频
    denied: bool = False                # 是否直接拒绝
    denied_reason: str | None = None    # 拒绝原因代码
    confirm_reason: str = ""            # 要求确认的原因


@dataclass
class ToolPolicy:
    """单个智能体的工具策略，以 JSON 形式存于 ``t_ai_agent.tool_policy``。"""

    enabled: list[str] = field(default_factory=list)      # 非空即进入白名单模式
    disabled: list[str] = field(default_factory=list)     # 显式禁用，优先级最高
    require_confirmation: list[str] = field(default_factory=list)  # 额外要求确认的工具
    rate_limit_overrides: dict[str, dict[str, int]] = field(default_factory=dict)

    @classmethod
    def parse(cls, raw: str | dict | None) -> ToolPolicy:
        """从数据库原始值解析策略。

        数据库里可能存的是 JSON 字符串、已解析的字典，或者干脆是脏数据。
        任何解析失败都退化为"空策略"（即全部工具可用、无额外限制），
        而不是抛错——策略坏了不该让整个客服不可用。
        """
        if not raw:
            return cls()
        data: Any = raw
        if isinstance(raw, str):
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                return cls()
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=[str(x) for x in data.get("enabled", []) or []],
            disabled=[str(x) for x in data.get("disabled", []) or []],
            require_confirmation=[
                str(x) for x in data.get("require_confirmation", []) or []
            ],
            rate_limit_overrides={
                str(k): {kk: int(vv) for kk, vv in (v or {}).items()}
                for k, v in (data.get("rate_limit", {}) or {}).items()
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "disabled": self.disabled,
            "require_confirmation": self.require_confirmation,
            "rate_limit": self.rate_limit_overrides,
        }

    def allows(self, name: str) -> bool:
        """判断某工具是否允许调用。

        禁用清单优先于启用白名单：即使一个工具同时在两个清单里，
        也以"禁用"为准。这是保守取向——安全侧的错误比可用性的错误代价小。
        """
        if name in self.disabled:
            return False
        if self.enabled and name not in self.enabled:
            return False
        return True


class PolicyGuard:
    """每次工具调用前的风险、限流与幂等闸门。"""

    def __init__(
        self,
        policy: ToolPolicy | None = None,
        redis_client: Any = None,
        idempotency_ttl_s: int = 3600,
    ) -> None:
        self.policy = policy or ToolPolicy()
        self._redis = redis_client
        self._memory: dict[str, Any] = {}   # Redis 不可用时的进程内降级存储
        self.idempotency_ttl_s = idempotency_ttl_s

    # --- 存储后端辅助方法 ------------------------------------------------
    def _client(self) -> Any:
        """惰性获取 Redis 客户端；拿不到就返回 None，走内存降级。"""
        if self._redis is not None:
            return self._redis
        try:
            from kf_agent.infra.redis import get_redis

            self._redis = get_redis()
        except Exception:  # pragma: no cover - 单元测试环境通常没有 Redis
            self._redis = None
        return self._redis

    async def _incr(self, key: str, ttl_s: int) -> int:
        """自增计数器，用于限流窗口。

        Redis 出任何异常都 fail-open（降级到内存计数），理由很直接：
        限流是为了保护系统，但绝不能因为 Redis 挂了就让客户发不出消息。
        """
        client = self._client()
        if client is not None:
            try:
                value = await client.incr(key)
                if value == 1:
                    # 只在第一次自增时设过期，避免每次调用都把 TTL 往后推。
                    await client.expire(key, ttl_s)
                return int(value)
            except Exception:  # fail-open：绝不因 Redis 故障阻断客服流量
                pass
        bucket, _, _ = key.rpartition(":")
        count, expires = self._memory.get(key, (0, 0.0))
        if time.time() > expires:
            count = 0
        count += 1
        self._memory[key] = (count, time.time() + ttl_s)
        return count

    async def _get(self, key: str) -> Any:
        client = self._client()
        if client is not None:
            try:
                return await client.get(key)
            except Exception:
                pass
        entry = self._memory.get(key)
        if not entry:
            return None
        value, expires = entry if isinstance(entry, tuple) else (entry, 0)
        if time.time() > expires:
            self._memory.pop(key, None)
            return None
        return value

    async def _set(self, key: str, value: str, ttl_s: int) -> None:
        client = self._client()
        if client is not None:
            try:
                await client.set(key, value, ex=ttl_s)
                return
            except Exception:
                pass
        self._memory[key] = (value, time.time() + ttl_s)

    # --- 策略判定 --------------------------------------------------------
    def _limits(self, spec: ToolSpec) -> dict[str, int]:
        """合并限流配置：组织级覆盖优先于工具声明的默认值。"""
        limits = dict(spec.rate_limit)
        limits.update(self.policy.rate_limit_overrides.get(spec.name, {}))
        return limits

    async def _check_rate_limit(self, spec: ToolSpec, scope: str) -> bool:
        """判断是否超频。按"自然分钟"分桶：``时间戳 // 60``。

        这是固定窗口限流，实现简单、边界处可能出现双倍突发（跨分钟瞬间），
        但对客服工具调用量级而言完全够用，不值得引入滑动窗口的复杂度。
        """
        limits = self._limits(spec)
        per_minute = int(limits.get("calls_per_minute", 0) or 0)
        if per_minute <= 0:
            return False
        window = int(time.time() // 60)
        key = f"tool:rl:{scope}:{spec.name}:{window}"
        return await self._incr(key, 60) > per_minute

    def _build_confirm_prompt(self, spec: ToolSpec, args: dict[str, Any]) -> str:
        """生成确认话术（运行时文本，保持中文原文）。

        参数里含 token/secret/password 之类的键一律打码——确认话术会展示给客户，
        不能因为一次"确认"就把凭据泄露到聊天窗口里。
        """
        safe = {
            k: ("***" if any(t in k.lower() for t in ("token", "secret", "password")) else v)
            for k, v in args.items()
        }
        try:
            rendered = json.dumps(safe, ensure_ascii=False)
        except TypeError:
            rendered = str(safe)
        return f"即将执行 {spec.name}（参数：{rendered}），是否确认？回复「确认」或「取消」。"

    def _default_confirmation_prompt(self, spec: ToolSpec) -> str:
        """没有实际参数时的确认话术。"""
        return f"即将执行 {spec.name}，是否确认？回复「确认」或「取消」。"

    async def assess_risk(
        self,
        spec: ToolSpec,
        args: dict[str, Any],
        scope: str = "default",
    ) -> RiskAssessment:
        """给出本次调用的完整风险结论。

        判定顺序：策略禁用 -> 限流 -> 是否需要确认。
        禁用与限流都直接判死，不再继续往下算确认话术（省一次拼装）。
        """
        if not self.policy.allows(spec.name):
            return RiskAssessment(
                level=spec.risk_level,
                requires_confirmation=False,
                denied=True,
                denied_reason="tool_disabled_by_policy",
            )

        if await self._check_rate_limit(spec, scope):
            return RiskAssessment(
                level=spec.risk_level,
                requires_confirmation=False,
                rate_limit_exceeded=True,
                denied=True,
                denied_reason="rate_limit_exceeded",
            )

        # 两个来源取或：工具自身声明（写操作默认要确认）+ 组织策略额外指定。
        requires = (
            spec.confirm_required or spec.name in self.policy.require_confirmation
        )
        prompt = None
        if requires:
            # 有实际参数时把参数展示出来，客户才知道自己在确认什么；
            # 参数全空则用简化话术，避免出现"参数：{}"这种别扭文案。
            has_args = any(v not in (None, "", [], {}) for v in args.values())
            prompt = (
                self._build_confirm_prompt(spec, args)
                if has_args
                else self._default_confirmation_prompt(spec)
            )
        return RiskAssessment(
            level=spec.risk_level,
            requires_confirmation=requires,
            confirmation_prompt=prompt,
            confirm_reason="risk_level_write" if requires else "",
        )

    # --- 幂等 ------------------------------------------------------------
    @staticmethod
    def idempotency_key(spec_name: str, args: dict[str, Any], explicit: str | None = None) -> str:
        """生成幂等键。

        优先使用调用方给的显式键（通常由"运行 id + 调用 id"组成，颗粒度更准）。
        没有显式键时退化为参数内容哈希，``sort_keys=True`` 保证同样的参数
        无论键顺序如何都算出同一个哈希——否则模型换个参数顺序就能绕过幂等，
        同一笔工单会被建两次。
        """
        if explicit:
            return f"tool:idem:{spec_name}:{explicit}"
        digest = hashlib.sha256(
            json.dumps(args, sort_keys=True, ensure_ascii=False, default=str).encode()
        ).hexdigest()[:32]
        return f"tool:idem:{spec_name}:{digest}"

    async def check_idempotency(self, key: str) -> dict | None:
        """查缓存结果。返回 None 表示没命中，可以正常执行。"""
        cached = await self._get(key)
        if cached is None:
            return None
        try:
            return json.loads(cached) if isinstance(cached, str) else cached
        except json.JSONDecodeError:
            # 缓存内容损坏时当作未命中：宁可多执行一次，也不要拿脏数据糊弄模型。
            return None

    async def record_call(self, key: str, result: Any) -> None:
        """把执行结果写入幂等缓存（默认保留 1 小时）。"""
        try:
            payload = json.dumps(result, ensure_ascii=False, default=str)
        except TypeError:
            payload = json.dumps(str(result))
        await self._set(key, payload, self.idempotency_ttl_s)
