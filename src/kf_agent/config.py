"""kf-agent 的全局配置，基于 Pydantic Settings 读取环境变量。

约定：所有环境变量统一加 ``KF_AGENT_`` 前缀，例如 ``database_url`` 对应
``KF_AGENT_DATABASE_URL``。这样做的好处是同一个 shell 里跑多个服务时不会互相污染。

``extra="ignore"`` 让 .env 里存在未声明的键也不会报错——配置文件通常比代码
多一点历史遗留项，为此让进程起不来是不划算的。
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings

# .env 的绝对路径。用绝对路径而不是相对路径，是为了让应用在任意工作目录下
# 启动都能读到同一份配置（命令行、容器、IDE 调试器的工作目录往往不同）。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_ENV_FILE = _PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """从环境变量加载的全局配置（前缀 ``KF_AGENT_``）。"""

    # === 应用 ===
    environment: Literal["dev", "staging", "prod"] = "dev"
    debug: bool = False

    # === 数据库 ===
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/kf_agent"
    db_pool_size: int = 20        # 常驻连接数
    db_max_overflow: int = 10     # 高峰期允许的溢出连接

    # === 向量库 ===
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333
    qdrant_api_key: str | None = None
    # 三类向量分开存不同集合：知识检索、长期记忆、意图示例的向量维度与更新频率都不同，
    # 混在一个集合里既浪费索引也互相干扰。
    qdrant_collection_knowledge: str = "knowledge_chunks"
    qdrant_collection_memory: str = "agent_memories"
    qdrant_collection_intent: str = "intent_examples"

    # === 缓存与消息通道（Redis）===
    redis_url: str = "redis://localhost:6379/0"
    #: 通过 Redis 发布订阅把 WebSocket 推送扇出到所有副本（以及独立的 outbox 工作进程），
    #: 这样每个已连接客户端都能收到。
    #: 默认关闭：单进程开发不需要；没部署 Redis 却打开它，只会让每次推送多一次失败尝试。
    ws_redis_enabled: bool = False
    ws_redis_channel: str = "kf:ws:broadcast"

    # === 模型网关（LiteLLM 与各厂商）===
    openai_api_key: str | None = None
    openai_api_base: str | None = None  # OpenAI 兼容代理的 base URL
    default_model: str = "gpt-4o-mini"   # 未指定模型时使用
    anthropic_api_key: str | None = None
    dashscope_api_key: str | None = None
    deepseek_api_key: str | None = None

    # === 长期记忆（Mem0）===
    mem0_llm_model: str = "gpt-4o-mini"
    mem0_embedder_model: str = "text-embedding-3-small"
    mem0_search_top_k: int = 8               # 召回条数
    mem0_search_threshold: float = 0.3       # 相似度下限，低于此值视为不相关

    # === 检索重排 ===
    #: ``lexical``（本地、确定性、不需要密钥）或 ``dashscope``（GTE 重排服务）。
    rerank_provider: Literal["lexical", "dashscope"] = "lexical"
    rerank_model: str = "gte-rerank-v2"
    #: 未单独配置时回落到 ``dashscope_api_key``。
    rerank_api_key: str | None = None
    #: 硬性时间预算：超过这个时间就不再等待，直接沿用召回顺序。
    #: 重排是"让结果更准"的增强，不能为了它把整个回答拖慢。
    rerank_timeout_ms: int = 200

    # === 意图识别 ===
    intent_llm_model: str = "gpt-4o-mini"
    intent_llm_timeout_ms: int = 800
    intent_llm_retry: int = 1
    intent_few_shot_k: int = 5     # 提示词里放几条示例

    # === 智能体主循环 ===
    agent_max_steps: int = 6                        # 单轮最多几步，防死循环
    circuit_breaker_failure_threshold: int = 3      # 连续失败几次熔断
    circuit_breaker_reset_timeout_s: int = 60       # 熔断后冷却多久
    tool_retry_max: int = 2
    max_cost_per_run_usd: float = 0.50              # 单轮成本上限，超出即转人工
    rag_evidence_token_budget: int = 4000           # 检索证据占用的 token 预算
    history_max_messages: int = 20                  # 历史对话最多带多少条

    # === 可观测性（Langfuse）===
    #: 用 3001 是为了避开 Next.js 开发服务器占用的 3000。
    langfuse_host: str = "http://localhost:3001"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    #: 可选的 Langfuse 托管系统提示词（留空则用内置 SYSTEM_PROMPT）。
    #: 智能体每轮解析一次 ``langfuse_prompt_label``，并把模型生成关联到那个具体版本。
    langfuse_prompt_name: str = ""
    langfuse_prompt_label: str = "production"
    #: SDK 缓存已解析提示词的时长（秒），超过后重新拉取。
    langfuse_prompt_cache_ttl_s: int = 60

    # === 员工鉴权 ===
    #: 默认空字符串——生产环境必须显式配置为强随机值，否则启动即失败。
    auth_secret_key: str = ""
    auth_token_ttl_hours: int = 12
    auth_password_login_enabled: bool = True
    #: 是否在 ``/api/dashboard`` 与 ``/api/ws/dashboard`` 上强制校验员工会话
    #: （对齐 agent-desk 的 dashboardGroup 鉴权中间件）。
    #: 只在自动化测试里为了免去登录往返才关闭，生产环境必须开启。
    dashboard_auth_enabled: bool = True

    # === 单点登录（可选）===
    wxwork_corp_id: str | None = None
    wxwork_agent_id: str | None = None
    wxwork_secret: str | None = None
    wxwork_redirect_uri: str | None = None
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_redirect_uri: str | None = None

    # === 客户会话 ===
    #: 与员工令牌使用不同密钥，两条信任域必须隔离。
    customer_session_secret: str = ""
    customer_session_ttl_minutes: int = 120

    # === HTTP 限流（middleware/rate_limit.py）===
    #: 保护公网入口：登录、访客会话签发与消息接口的每分钟请求数上限。
    #: 设为 0 可单独关闭某条规则；``rate_limit_enabled=False`` 整体关闭
    #: （仅建议内网压测时使用）。计数走 Redis，Redis 故障降级为进程内计数，
    #: 不会退回完全放行。
    rate_limit_enabled: bool = True
    rate_limit_login_per_minute: int = 10
    rate_limit_session_exchange_per_minute: int = 20
    rate_limit_default_per_minute: int = 240

    # === 反向代理 ===
    #: 逗号分隔的受信代理 CIDR（如 ``10.0.0.0/8,173.245.48.0/20``）。
    #: 配置后才从 ``X-Forwarded-For`` 解析客户端真实 IP（登录风控、限流用）；
    #: 留空则信任 socket 对端。部署在 nginx/caddy 之后**必须**配置，
    #: 否则所有请求的 IP 都是代理地址，攻击者还能靠伪造 XFF 绕过风控。
    trusted_proxies: str = ""

    # === 输入与上传限制 ===
    #: 访客消息正文上限（字符）。正文会进入 LLM 上下文，无上限等于把
    #: "无限烧 token" 的入口敞开。前端粘贴长文本时会被拒，属预期行为。
    message_max_length: int = 8000
    #: 消息 payload（JSON 元数据字符串）上限。
    message_payload_max_length: int = 20000
    #: 上传大小硬上限（字节）。
    upload_max_bytes: int = 20 * 1024 * 1024
    #: 上传扩展名白名单（逗号分隔）。``upload_image`` 只允许前者，
    #: ``upload_attachment`` 允许后者；不在白名单的文件直接拒绝。
    #: 曾经任何类型都能上传并从公开的 /uploads 服出，等于免费图床/恶意文件托管。
    upload_image_extensions: str = "png,jpg,jpeg,gif,webp"
    upload_attachment_extensions: str = (
        "png,jpg,jpeg,gif,webp,pdf,doc,docx,xls,xlsx,ppt,pptx,txt,csv,md,json,zip"
    )

    # === CORS 与安全响应头 ===
    #: 逗号分隔的 CORS 白名单（如 ``https://support.example.com,https://www.example.com``）。
    #: **留空 = 反射任意 Origin**（保持访客组件跨域嵌入的默认兼容）；
    #: 配置后仅白名单内的 Origin 拿到 CORS 头，其余跨域读取会被浏览器拦截。
    #: 上生产后建议配置成实际会嵌入组件的站点列表。
    cors_allowed_origins: str = ""
    #: 框架嵌入策略：``allow-all``（默认，保持访客聊天页可被任意站点 iframe）、
    #: ``sameorigin``、或逗号分隔的祖先列表（如 ``https://shop.example.com``）。
    security_frame_policy: str = "allow-all"
    #: 仅在确有 TLS 终止（反代）时开启；开启后响应携带 HSTS 头。
    security_hsts_enabled: bool = False

    # === 渠道接入 ===
    channel_webhook_secret: str | None = None  # /api/third 回调的共享密钥

    # === Outbox 投递 ===
    outbox_poll_interval_s: float = 1.0
    #: 是否在 API 进程内跑消费循环。单进程开发/演示很方便，
    #: 而且进程内 WebSocket 推送必须靠它才有效；
    #: 生产环境应改用独立的 ``python -m kf_agent.worker``。
    outbox_inline_worker: bool = False

    # === 人工分配（P1-4）===
    #: 没有 ``assignment-config`` 记录时使用的默认策略：
    #: round_robin / least_active / skill。
    assignment_strategy: str = "least_active"
    #: 无人在岗时的兜底方式：queue / ticket / leave_message。
    assignment_fallback_mode: str = "queue"
    #: 坐席超过多少秒未响应就把会话收回重新分配。
    assignment_timeout_seconds: int = 300
    #: 同一会话最多被收回几次，超过则丢回队列。
    assignment_max_reassign: int = 2
    #: 工作进程扫描超时的间隔；设为 0 关闭后台回收。
    assignment_sweep_interval_s: float = 30.0

    # === 对象存储（P2-4）===
    #: ``local`` 存到 ``upload_dir`` 目录；``oss`` 走阿里云对象存储。
    storage_backend: Literal["local", "oss"] = "local"
    upload_dir: str = "/tmp/kf-agent-uploads"
    oss_endpoint: str | None = None
    oss_bucket: str | None = None
    oss_access_key_id: str | None = None
    oss_access_key_secret: str | None = None
    #: 配置后 URL 形如 ``<base>/<key>``，不再生成签名 URL（用于 CDN 域名）。
    oss_public_base_url: str | None = None
    oss_signed_url_ttl_seconds: int = 3600

    # === 定时任务（P2-3）===
    #: ``python -m kf_agent.cron`` 检查到期任务的间隔（秒）。
    cron_interval_s: float = 15.0
    #: Outbox 巡检的频率；设为 0 关闭该任务。
    cron_outbox_inspection_interval_s: float = 300.0
    #: 任务失败时向该地址 POST 一个 JSON 告警体；留空则只写日志。
    cron_alert_webhook: str | None = None

    # === 合规 ===
    enable_pii_redaction: bool = True

    # === 日志与可观测性 ===
    #: 日志级别（DEBUG/INFO/WARNING/ERROR），贯穿 structlog 与 stdlib。
    log_level: str = "INFO"
    #: 容器/采集环境开 JSON 输出；本地开发默认控制台美化。
    log_json: bool = False
    #: 就绪探针（/api/health/ready）单依赖探测超时秒数。
    health_probe_timeout_s: float = 2.0
    #: Prometheus 指标端点（/api/metrics）默认关闭；开启后建议配置 token。
    metrics_enabled: bool = False
    metrics_token: str = ""
    #: Sentry 错误上报（可选）。留空即完全关闭，不引入任何运行时开销。
    sentry_dsn: str = ""
    #: Sentry 采样率（0.0-1.0）。
    sentry_traces_sample_rate: float = 0.0

    # === 采样与留存 ===
    # 成功/失败链路分别采样：失败链路始终强制保留（见 observability.force_keep_trace），
    # 成功链路按此比率做确定性采样。两者都是 1.0 表示全量采集。
    trace_sample_rate_success: float = 1.0
    trace_sample_rate_failure: float = 1.0
    # 期望的链路留存天数。Langfuse 的 retention 是项目级服务端设置，SDK 没有
    # per-trace 参数；此值用于运维对齐（在 Langfuse 项目设置里配成同样天数）。
    trace_retention_days: int = 30

    model_config = {"env_file": str(_ENV_FILE), "env_prefix": "KF_AGENT_", "extra": "ignore"}

    @model_validator(mode="after")
    def _validate_prod_secrets(self) -> Settings:
        """生产环境强制强随机的签名密钥，杜绝用弱默认值上线。"""
        if self.environment != "prod":
            return self
        weak = ("", "change-me-in-production", "dev-secret-key-kf-agent", "dev-customer-session-secret")
        for name, value in (
            ("KF_AGENT_AUTH_SECRET_KEY", self.auth_secret_key),
            ("KF_AGENT_CUSTOMER_SESSION_SECRET", self.customer_session_secret),
        ):
            if not value or value in weak or len(value) < 16:
                raise ValueError(f"生产环境必须配置强随机的 {name}（长度 ≥ 16）")
        return self

    @model_validator(mode="after")
    def _warn_weak_secrets_outside_prod(self) -> Settings:
        """非生产环境用弱密钥时打显式告警。

        曾经只在 ``environment=prod`` 时强制校验：忘了设 environment 的
        "准生产"部署会带着 ``change-me-in-production`` 静默跑起来，
        任何人都能伪造员工与访客令牌。这里补一条启动期可见的告警。
        """
        if self.environment == "prod":
            return self
        weak = ("", "change-me-in-production", "dev-secret-key-kf-agent", "dev-customer-session-secret")
        weak_names = [
            name
            for name, value in (
                ("KF_AGENT_AUTH_SECRET_KEY", self.auth_secret_key),
                ("KF_AGENT_CUSTOMER_SESSION_SECRET", self.customer_session_secret),
            )
            if not value or value in weak or len(value) < 16
        ]
        if weak_names:
            import sys

            print(
                "WARNING: weak/missing signing secrets: "
                + ", ".join(weak_names)
                + " — tokens are forgeable! Set strong random values "
                "(openssl rand -hex 32) before any non-local deployment.",
                file=sys.stderr,
            )
        return self


settings = Settings()
