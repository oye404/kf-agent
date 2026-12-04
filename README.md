<div align="center">

# kf-agent

**面向企业与电商场景的 AI 智能客服与人机协同平台**

[中文](README.md) | [English](README.en.md)

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.3+-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-Ready-6D28D9)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

</div>

---

## 简介

**kf-agent** 是一套可私有化部署的全栈 AI 客服系统，覆盖 **「售前选品促单 + 售后查单履约 + 业务规则守底线 + 人工工作台无缝接管」** 完整业务闭环。

不同于单纯的问答套壳机器人，kf-agent 将大模型编排（LangGraph + LiteLLM）、知识库 RAG 检索重排（Qdrant）、标准业务系统协议（MCP）、可靠异步投递（Outbox）与实时人工坐席工作台（WebSocket）深度整合，支持两行 `<script>` 嵌入任意官网 / 独立站，内置「栖光生活 LUMIHOME」全套电商演示商城与模拟订单服务。

---

## 核心特性

### 1. 多角色 AI 智能体与可控编排
- 支持按业务线配置多个独立 AI 角色（如 **售前顾问 / 售后专家 / VIP 专属顾问**），各自绑定专属知识库、FAQ、服务流程（Skills / SOP）、工作流及 MCP 工具白名单。
- 基于 **LangGraph** 的 ReAct 智能体主循环，内置单轮步数限制、单轮成本上限熔断、工具失败重试、熔断器（Circuit Breaker）与高风险写操作人工确认检查点（HITL）。
- 基于 **LiteLLM** 统一模型网关，灵活切换 DeepSeek、通义千问（DashScope）、OpenAI、Anthropic 等国内外大模型。

### 2. 知识库 RAG 与长期记忆
- 基于 **Qdrant** 向量检索与 **Lexical / DashScope GTE Rerank** 重排，支持文档切块、FAQ 精准匹配、检索证据 Token 预算控制与命中率统计。
- 集成 **Mem0** 客户长期记忆，通过 Outbox 异步冷写入，持续沉淀客户偏好与历史上下文。

### 3. MCP 标准协议直连业务系统
- 内置 **Model Context Protocol (MCP)** 客户端，支持接入企业自有订单、ERP、库存、物流或预约系统。
- 仓库自带示例 MCP 服务（`examples/mcp-server/server.py`），开箱即可体验实时 SKU 库存查询、订单查询与物流轨迹追踪。

### 4. 实时人工工作台与经营驾驶舱
- **经营驾驶舱（`/dashboard`）**：展示 AI 接待占比、近 7/30 天咨询趋势、会话状态分布、知识库命中率、团队负载与异常告警。
- **人工接待工作台（`/workbench`）**：WebSocket 实时会话收发、一键认领/转接、客户 CRM 档案、工单流转、快捷回复与标签管理；支持轮询/最少活跃/技能组分配策略与超时自动回收。
- **品牌嵌入式浮窗 SDK & 演示站（`/support/demo`）**：提供轻量嵌入式聊天组件与完整「栖光生活 LUMIHOME」演示商城，支持多色板（栖光暖金 / 星轨蓝 / 极光青 / 石墨灰）、明暗主题及中英双语切换。

### 5. 生产级安全与可观测性
- **双信任域隔离**：员工端（JWT + RBAC + 可选 OIDC / 企业微信 SSO）与访客端（独立 Customer Session Token）完全隔离。
- **公网入口防护**：基于 Redis 的 HTTP 限流（Redis 故障时自动降级进程内计数）、输入长度与上传白名单校验、CORS 白名单、安全响应头及 PII 脱敏。
- **可靠异步与可观测**：数据库事务内写 Outbox + 独立消费进程（`kf_agent.worker`）与定时巡检（`kf_agent.cron`）；内置结构化日志（structlog）、就绪探针（`/api/health/ready`）、Prometheus 指标（`/api/metrics`）、Sentry 及 Langfuse 链路追踪。

---

## 系统架构

```mermaid
flowchart LR
    subgraph Client["客户端 / 接入层"]
        Widget["官网嵌入式浮窗 SDK\n(/support/demo)"]
        Admin["管理后台 & 驾驶舱\n(/dashboard)"]
        Workbench["人工客服工作台\n(/workbench)"]
    end

    subgraph Backend["FastAPI 后端 (kf_agent)"]
        API["REST API & WebSocket Hub\n(鉴权 / 限流 / 安全头)"]
        Agent["LangGraph 智能体引擎\n(意图识别 / RAG / 规则校验 / HITL)"]
        Worker["Outbox Worker & Cron\n(渠道投递 / 记忆写入 / 超时回收)"]
    end

    subgraph Infra["基础设施与外部能力"]
        PG[(PostgreSQL 16)]
        Redis[(Redis 7)]
        Qdrant[(Qdrant 向量库)]
        LLM["LiteLLM 网关\n(DeepSeek / Qwen / OpenAI)"]
        MCP["MCP 业务系统\n(订单 / 库存 / 物流 / ERP)"]
        Obs["Langfuse / Prometheus / Sentry"]
    end

    Widget & Admin & Workbench <--> API
    API --> Agent
    API --> PG & Redis
    Agent --> LLM & Qdrant & MCP & PG
    Worker --> PG & Redis
    Agent -.-> Obs
```

---

## 技术栈

| 层级 | 技术选型 |
| :--- | :--- |
| **后端框架** | Python 3.12 · FastAPI · Uvicorn · Pydantic v2 |
| **AI 编排与模型** | LangGraph · LiteLLM · Mem0 · MCP (`mcp>=1.0`) |
| **数据与缓存** | PostgreSQL 16 · SQLAlchemy 2.0 (asyncpg) · Alembic · Qdrant · Redis 7 |
| **前端框架** | Next.js 16 (Turbopack) · React 19 · TypeScript · Tailwind CSS 4 · shadcn/ui · Zustand · Recharts |
| **可观测与运维** | Langfuse · Structlog · Prometheus · Sentry · Docker Compose |

---

## 快速开始

### 环境要求
- Python `3.12`（推荐使用 `uv`）
- Node.js `20+` 与 `pnpm`
- Docker / Docker Compose（或 Colima）

### 1. 启动基础设施

```bash
# 启动 PostgreSQL、Redis、Qdrant（如需 Langfuse 观测栈，一并启动全部服务）
docker compose -f docker/docker-compose.yml up -d postgres redis qdrant
```

> 如需包含 Langfuse v4 完整链路追踪栈，可直接运行 `docker compose -f docker/docker-compose.yml up -d`（Langfuse UI 端口 `3001`）。

### 2. 配置环境变量

```bash
cp .env.example .env
cp web/.env.example web/.env.local
```

编辑 `.env`，至少填入：
- `KF_AGENT_DATABASE_URL`（与 Docker PostgreSQL 凭据一致）
- 任一模型提供商密钥（如 `KF_AGENT_DEEPSEEK_API_KEY` / `KF_AGENT_OPENAI_API_KEY` / `KF_AGENT_DASHSCOPE_API_KEY`）及 `KF_AGENT_DEFAULT_MODEL`
- 强随机密钥：`KF_AGENT_AUTH_SECRET_KEY`、`KF_AGENT_CUSTOMER_SESSION_SECRET`

编辑 `web/.env.local`：
```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
```

### 3. 安装依赖并初始化数据库

```bash
# 安装后端依赖
uv sync

# 建表 + 初始化内置角色、权限目录与默认管理员（admin / KfAgent@2026）
uv run python scripts/bootstrap_admin.py

# （可选）一键导入「栖光生活 LUMIHOME」全套电商演示数据（含知识库、MCP 与 3 个 AI 角色）
uv run python scripts/reset_admin_data.py
# 若离线运行可跳过向量索引：
# uv run python scripts/reset_admin_data.py --no-index
```

### 4. 启动前后端服务

**启动后端（单进程开发模式，内置 Outbox 消费与 WebSocket 推送）：**

```bash
KF_AGENT_OUTBOX_INLINE_WORKER=true uv run uvicorn kf_agent.main:app --host 0.0.0.0 --port 8000 --reload
```

> 生产环境建议关闭 `KF_AGENT_OUTBOX_INLINE_WORKER`，开启 `KF_AGENT_WS_REDIS_ENABLED=true`，并独立运行后台进程：
> ```bash
> uv run python -m kf_agent.worker   # Outbox 异步投递与坐席超时回收
> uv run python -m kf_agent.cron     # 定时巡检任务
> ```

**启动前端：**

```bash
pnpm --dir web install
pnpm --dir web dev
```

### 5. 访问入口

| 页面 / 端点 | 地址 | 说明 |
| :--- | :--- | :--- |
| **管理后台 & 经营驾驶舱** | http://localhost:3000/dashboard | 默认账号 `admin` / `KfAgent@2026`（上线前请务必修改） |
| **人工客服工作台** | http://localhost:3000/workbench | 实时会话接待、认领转接与工单协同 |
| **品牌演示商城（嵌入式浮窗）** | http://localhost:3000/support/demo | 体验售前 / 售后 / VIP 三角色实时查库与查单 |
| **后端 API 文档（Swagger）** | http://localhost:8000/api/docs | OpenAPI 交互式接口文档 |
| **就绪探针** | http://localhost:8000/api/health/ready | 实时探测 DB / Redis / Qdrant 健康状态 |

---

## 目录结构

```text
kf-agent/
├── src/kf_agent/           # Python 后端源码
│   ├── agent/              # LangGraph 主循环、熔断器、HITL 检查点、技能与输出校验
│   ├── api/                # REST 路由、WebSocket Hub、访客鉴权、健康探针与 Prometheus 指标
│   ├── auth/               # RBAC 权限目录与角色校验
│   ├── channels/           # 多渠道适配器
│   ├── cron/               # 定时任务调度器与 Outbox 巡检
│   ├── demo/               # 演示数据与「栖光生活」电商目录
│   ├── infra/              # DB / Redis / Qdrant / 日志脱敏 / 限流 / Langfuse 观测
│   ├── intent/             # 意图识别与少样本召回
│   ├── knowledge/          # 知识库切块、FAQ、混合检索与重排
│   ├── llm/                # LiteLLM 统一网关与流式事件
│   ├── mcp/                # MCP 客户端与工具发现
│   ├── memory/             # Mem0 长期记忆封装
│   ├── middleware/         # 鉴权、限流、CORS、安全头、PII 脱敏
│   ├── models/             # SQLAlchemy 2.0 ORM 模型
│   ├── outbox/             # 事务 Outbox 消费者与投递处理器
│   ├── repositories/       # 数据访问层与消息投影
│   ├── services/           # 坐席分配、客户识别、会话与工单领域服务
│   ├── tools/              # 工具分发器与内置业务工具
│   └── workflow/           # 业务流程编排引擎
├── web/                    # Next.js 16 前端（管理后台 + 工作台 + 访客聊天页 + 嵌入式 SDK）
├── alembic/                # 数据库基线迁移脚本
├── docker/                 # PostgreSQL / Redis / Qdrant / Langfuse Compose 编排
├── examples/mcp-server/    # 示例 stdio MCP 订单物流服务
├── scripts/                # 初始化管理员、导入演示数据、权限生成与契约检查脚本
└── tests/                  # 单元测试与集成测试套件
```

---

## 开发与测试

```bash
# 后端单元测试
uv run pytest

# 后端代码风格与类型检查
uv run ruff check .
uv run mypy src

# 前端类型检查与 Lint
pnpm --dir web typecheck
pnpm --dir web lint

# 构建嵌入式客服浮窗 SDK（输出至 web/public/sdk/agent-desk-sdk.min.js）
pnpm --dir web build:sdk
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
