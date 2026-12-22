<div align="center">

# kf-agent

**面向企业与电商场景的全栈 AI 智能客服与人机协同平台**

[中文](README.md) | [English](README.en.md)

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.3+-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-Ready-6D28D9)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

[核心特性](#核心特性) · [界面预览](#界面预览) · [系统架构](#系统架构) · [核心流程图](#核心流程图) · [快速开始](#快速开始) · [集成指南](#集成指南) · [生产部署](#生产部署与运维)

</div>

<p align="center">
  <img src="docs/images/demo-storefront.png" alt="栖光生活 LUMIHOME 演示商城与嵌入式 AI 客服浮窗" width="100%" />
</p>

---

## 项目简介

**kf-agent** 是一套可私有化部署的全栈 AI 客服与人机协同平台，围绕 **「售前选品促单 → 售后查单履约 → 策略规则守底线 → 人工工作台无缝接管」** 打造完整业务闭环。

不同于简单的 Prompt 套壳问答机器人，kf-agent 将可控智能体编排（**LangGraph + LiteLLM**）、知识库混合检索重排（**Qdrant + Rerank**）、标准业务系统协议（**MCP**）、事务 Outbox 可靠投递（**PostgreSQL + Worker**）与实时坐席工作台（**WebSocket**）深度整合：

- **两行 `<script>` 即可嵌入**：提供轻量级嵌入式客服浮窗 SDK（`agent-desk-sdk.min.js`），原生适配桌面端与移动端，支持匿名访客与宿主系统 JWT 会员身份透传。
- **开箱即用的完整演示场景**：内置「**栖光生活 LUMIHOME**」品质生活智能小家电演示商城、11 款真实同步 SKU 库存、模拟订单物流与示例 MCP 服务，启动即可体验售前/售后/VIP 多角色 AI 客服实时查库、查单与转人工闭环。
- **全渠道统一接入**：除官网 Web 浮窗外，内置企业微信、Telegram、Slack、飞书/Lark、Discord、Zalo 与邮件转工单 7 类外部渠道适配器。

---

## 核心特性

| 能力域 | 核心能力说明 |
| :--- | :--- |
| **多角色 AI 编排** | 支持配置多个独立 AI 角色（如 **售前顾问 / 售后专家 / VIP 专属顾问**），分别绑定专属知识库、FAQ、服务流程（Skills / SOP）、DAG 工作流与 MCP 工具白名单；支持 Revision 发布管理与一键启停。 |
| **可控 ReAct 主循环** | 基于 **LangGraph StateGraph** 编排，内置单轮步数上限、单轮成本上限熔断、LLM/工具双熔断器（Circuit Breaker）、工具幂等与限流、`[KB-id]` 引用幻觉一票否决闸门，以及高风险写操作人工确认检查点（HITL）。 |
| **混合 RAG 与长期记忆** | 基于 **Qdrant** 向量召回 + **PostgreSQL 词法自动降级** + **Lexical / DashScope GTE Rerank** 重排，结合 FAQ 精准匹配与 Token 预算控制；集成 **Mem0** 异步冷写入客户长期记忆。 |
| **MCP 业务系统直连** | 内置 **Model Context Protocol (MCP)** 客户端与动态工具发现，外部工具与内置工具走同一套 `PolicyGuard` 鉴权、脱敏、审计与确认链路，轻松直连订单、ERP、库存、物流与预约系统。 |
| **实时工作台与驾驶舱** | **经营驾驶舱**提供 AI 接待占比、近 7/30 天咨询趋势、状态分布与超时告警；**人工工作台**支持 WebSocket 实时收发、员工抢接中断 AI、轮询/最少活跃/技能组智能派单、排班兜底、超时自动回收、客户 CRM 与工单流转。 |
| **生产级安全与观测** | 员工端（JWT + RBAC + 可选 OIDC / 企微 SSO）与访客端（独立 Customer Session Token）**双信任域隔离**；Redis 限流（故障自动降级进程内计数，绝不 fail-open）、PII 自动脱敏、结构化日志、`/api/health/ready` 就绪探针、Prometheus `/api/metrics`、Sentry 与 Langfuse v4 全链路追踪。 |

---

## 界面预览

### 1. 经营驾驶舱（`/dashboard`）

实时掌握 AI 接待占比、今日新增咨询、当前处理中与待分配会话、在线客服负载、近 7/30 天会话趋势曲线与会话状态分布。

<p align="center">
  <img src="docs/images/dashboard-overview.png" alt="客服经营驾驶舱" width="100%" />
</p>

### 2. 人工客服实时工作台（`/workbench`）

三栏式坐席工作台：左侧按状态筛选会话队列，中间实时查看 AI 接待过程（支持 Markdown 表格、实时库存/订单查询结果渲染）并随时接管回复，右侧聚合客户 CRM 档案、关联工单、会话标签与 AI 执行审计记录。

<p align="center">
  <img src="docs/images/workbench.png" alt="人工客服实时工作台" width="100%" />
</p>

### 3. 演示商城与嵌入式浮窗（桌面端 & 移动端自适应）

内置「栖光生活 LUMIHOME」官方商城演示页（`/support/demo`），支持一键切换 **售前顾问 / 售后专家 / VIP 专线**、明暗主题与风格色板，桌面端与移动端均深度适配。

<table>
  <tr>
    <td width="72%" align="center">
      <img src="docs/images/demo-storefront.png" alt="桌面端演示商城与展开浮窗" width="100%" />
      <br /><sub><b>桌面端</b>：官网商城 + 右下角嵌入式 AI 客服浮窗</sub>
    </td>
    <td width="28%" align="center">
      <img src="docs/images/demo-mobile.png" alt="移动端演示商城与悬浮入口" width="100%" />
      <br /><sub><b>移动端</b>：390×844 响应式布局与浮窗入口</sub>
    </td>
  </tr>
</table>

### 4. AI 客服能力与渠道配置后台

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/ai-agents.png" alt="多角色 AI 客服配置" width="100%" />
      <br /><sub><b>多角色 AI 客服（/dashboard/ai-agents）</b>：按业务线绑定模型、Skills 与 MCP 工具</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/mcp-integrations.png" alt="MCP 业务系统对接" width="100%" />
      <br /><sub><b>MCP 业务系统对接（/dashboard/mcp）</b>：一键连接并动态发现外部订单/库存/物流工具</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/images/channels.png" alt="多渠道接入管理" width="78%" />
      <br /><sub><b>多渠道接入（/dashboard/channels）</b>：按渠道路由到对应 AI Agent，并生成站点嵌入代码</sub>
    </td>
  </tr>
</table>

---

## 系统架构

```mermaid
flowchart TB
    subgraph Client["客户端与全渠道接入层"]
        direction LR
        Widget["官网嵌入式浮窗 SDK\n(agent-desk-sdk.min.js)"]
        Demo["栖光生活演示商城\n(/support/demo)"]
        Admin["管理后台 & 驾驶舱\n(/dashboard)"]
        Workbench["人工客服工作台\n(/workbench)"]
        ExtChannels["外部渠道 Webhook\n(企微 / Telegram / Slack / 飞书 / Discord / Zalo / Email)"]
    end

    subgraph Gateway["FastAPI API 与实时通信层 (kf_agent.api / middleware)"]
        direction LR
        REST["REST API\n(员工 JWT+RBAC / 访客 Session 双信任域)"]
        WSHub["WebSocket Hub\n(支持 Redis Pub/Sub 多副本广播)"]
        GuardMW["公网防护中间件\n(Redis 限流 / CORS / 安全头 / PII 脱敏)"]
    end

    subgraph Core["智能体编排与业务领域层"]
        direction LR
        Graph["LangGraph ReAct 引擎\n(意图识别 / Context Engine / 熔断 / 成本上限)"]
        RAG["知识库 RAG 引擎\n(FAQ / Qdrant 向量 / PG 词法降级 / Rerank)"]
        ToolGov["工具治理层\n(PolicyGuard / ToolDispatcher / HITL 检查点)"]
        Workflow["DAG 工作流 & Skills\n(SOP 指令注入 / 有向无环图执行器)"]
        Routing["人机协同与派单服务\n(轮询 / 最少活跃 / 技能组 / 排班兜底)"]
    end

    subgraph Async["可靠异步与定时任务层"]
        direction LR
        Worker["Outbox Worker\n(kf_agent.worker: 渠道投递 / Mem0 写入 / 超时回收)"]
        Cron["Cron 调度器\n(kf_agent.cron: 巡检与周期任务)"]
    end

    subgraph Infra["基础设施与外部能力"]
        direction LR
        PG[("PostgreSQL 16\n(业务数据 / Outbox / 文本块)")]
        Redis[("Redis 7\n(限流 / WS 广播 / 缓存)")]
        Qdrant[("Qdrant\n(知识向量索引)")]
        LLM["LiteLLM 模型网关\n(DeepSeek / Qwen / OpenAI / Anthropic)"]
        MCP["MCP 业务系统\n(订单 / 库存 / 物流 / ERP)"]
        Mem0["Mem0 长期记忆"]
        Obs["可观测栈\n(Langfuse v4 / Prometheus / Sentry / Structlog)"]
    end

    Widget & Demo & Admin & Workbench --> GuardMW
    ExtChannels --> GuardMW
    GuardMW --> REST & WSHub
    REST & WSHub --> Graph & Routing
    Graph --> RAG & ToolGov & Workflow
    Graph --> LLM
    RAG --> Qdrant & PG
    ToolGov --> MCP & PG
    REST & Routing --> PG & Redis
    Worker --> PG & Redis & ExtChannels & Mem0
    Cron --> PG & Redis
    Graph -.-> Obs
    REST -.-> Obs
```

---

## 核心流程图

### 1. LangGraph ReAct 智能体单轮执行流（含工具治理、HITL 与防幻觉闸门）

每一轮客户消息都会经过确定性的状态图执行；模型**只提议、不直接产生副作用**，所有工具调用均经过 `PolicyGuard` 与 `ToolDispatcher`，若员工在工作台抢先接入则会立刻触发 `interrupted` 中断并作废本轮 AI 产出。

```mermaid
flowchart TD
    Start(["收到访客消息"]) --> Prepare["prepare_turn\n意图分类 · 拉取托管 Prompt · 组装 Context/RAG/Skills"]
    Prepare --> CheckPre{"员工已抢占会话?"}
    CheckPre -- "是" --> Interrupted(["TERMINAL_INTERRUPTED\n作废本轮 AI 产出"])
    CheckPre -- "否" --> LLM["call_llm\n检查熔断器 & 成本上限 -> 调用 LiteLLM"]

    LLM --> Route{"route 条件路由"}
    Route -- "熔断打开 / 成本超限 /\n投诉或转人工意图 /\n输出 HANDOFF:" --> Handoff(["TERMINAL_HANDOFF\n触发智能派单转人工"])
    Route -- "存在工具调用\n且步数未超限" --> Tools["execute_tools\nPolicyGuard 裁决 -> ToolDispatcher 幂等执行\n(内置工具 / MCP 外部工具)"]
    Route -- "工具调用超最大步数\n或格式非法" --> Fallback(["TERMINAL_FALLBACK\n安全兜底并引导转人工"])
    Route -- "直接回复文本" --> Validate["validate_output\n校验 [KB-id] 引用是否存在于本轮证据"]

    Tools --> ToolState{"执行结果"}
    ToolState -- "写操作需确认\n(STATUS_CONFIRM)" --> HITL(["TERMINAL_HITL\n创建检查点挂起等待确认"])
    ToolState -- "工具要求转人工" --> Handoff
    ToolState -- "结果写回 tool 消息" --> CheckPre

    Validate -- "通过校验" --> Reply(["TERMINAL_REPLY\n落库并通过 SSE / WS / Outbox 推送"])
    Validate -- "命中引用幻觉\n(一票否决)" --> Fallback
```

### 2. 会话状态机与人机协同派单生命周期

系统通过单一真相来源 `ConversationStatus` 严格约束会话状态流转，并结合团队排班、派单策略与超时巡检，确保**永不漏单、永不悬空**。

```mermaid
stateDiagram-v2
    [*] --> AI_SERVING: 访客发起会话 (status = 1 / AI接待中)

    AI_SERVING --> PENDING: 客户要求转人工 / 投诉意图 / 熔断降级 (status = 2 / 待接入)
    AI_SERVING --> ACTIVE: 人工客服在工作台主动抢接 (中断当前 AI 轮次)
    AI_SERVING --> CLOSED: 咨询解决或会话超时关闭 (status = 4 / 已关闭)

    PENDING --> ACTIVE: 智能派单命中值班坐席 (round_robin / least_active / skill) 或客服手动认领 (status = 3)
    PENDING --> PENDING: 非值班时段 -> 队列等待 / 转工单 / 离线留言兜底
    PENDING --> CLOSED: 访客取消或超时关闭

    ACTIVE --> PENDING: 坐席超时未响应 (自动回收重派) 或转接其他技能组
    ACTIVE --> AI_SERVING: 人工处理完毕交还 AI 托管
    ACTIVE --> CLOSED: 坐席结单关闭 (status = 4 / 已关闭)

    CLOSED --> [*]
```

### 3. 知识库 RAG 混合检索与高可用降级链路

检索链路遵循 **「可用性优先于完整性」**：即使在没有 Embedding 密钥或 Qdrant 暂时不可用的离线/开发环境，也会自动熔断降级至 PostgreSQL 词法检索，确保客服主链路不中断。

```mermaid
flowchart LR
    subgraph Ingest["离线入库链路"]
        Doc["上传文档 / FAQ"] --> Chunk["段落边界切块\n(500 字符 / 60 字符重叠)"]
        Chunk --> PGChunk[("写入 PostgreSQL\nt_knowledge_chunk")]
        Chunk --> Embed["LiteLLM 批量向量化"]
        Embed --> QdrantUpsert[("Upsert 至 Qdrant\nknowledge_chunks")]
    end

    subgraph Query["在线检索链路"]
        UserQ["客户问题"] --> FAQ["FAQ 精准匹配"]
        UserQ --> VecCheck{"向量服务与 Qdrant 可用?"}
        VecCheck -- "可用" --> QdrantSearch["Qdrant 向量近邻召回"]
        VecCheck -- "不可用 / 熔断" --> LexFallback["自动降级\nPostgreSQL 词法检索"]
        FAQ & QdrantSearch & LexFallback --> Rerank["Rerank 重排\n(Lexical / DashScope GTE)"]
        Rerank --> Budget["Token 预算裁剪与去重"]
        Budget --> Inject["注入带 [KB-id] 标记的证据\n供模型作答与幻觉校验"]
    end
```

### 4. 全渠道消息收发与 Outbox 可靠投递时序图

```mermaid
sequenceDiagram
    autonumber
    participant Ext as 外部渠道 / Web 浮窗
    participant API as FastAPI 入口 (api/third & api/message)
    participant Agent as LangGraph 智能体引擎
    participant PG as PostgreSQL (业务表 + Outbox)
    participant Worker as Outbox Worker (kf_agent.worker)
    participant Mem0 as Mem0 长期记忆

    Ext->>API: Webhook 推送 / 发送消息
    API->>API: 渠道签名校验 + 归一化 InboundMessage + 幂等去重
    API->>PG: 持久化访客消息
    API->>Agent: 触发单轮 ReAct 推理 (RAG + MCP)
    Agent-->>API: 返回回复文本 / 转人工决策
    API->>PG: 同一事务写入 AI 回复 + Outbox 投递事件 + 记忆事件
    API-->>Ext: Web 端 via SSE/WS 实时推送；外部渠道快速 ACK

    loop 异步轮询消费
        Worker->>PG: 拉取待投递 Outbox 任务
        Worker->>Ext: 按渠道适配器格式 HTTP 推送回复
        alt 投递成功或 4xx / 未配置出站地址
            Worker->>PG: 标记完成（避免无效重试撑爆死信表）
        else 网络超时或 5xx
            Worker->>PG: 指数退避重试
        end
        Worker->>Mem0: 异步冷写入客户偏好与长期记忆
    end
```

---

## 技术栈

| 层级 | 核心技术 |
| :--- | :--- |
| **后端框架** | Python 3.12 · FastAPI · Uvicorn · Pydantic v2 · Pydantic Settings |
| **AI 编排与能力** | LangGraph 0.3+ · LiteLLM · MCP (`mcp>=1.0`) · Mem0 |
| **数据与存储** | PostgreSQL 16 · SQLAlchemy 2.0 (`asyncpg`) · Alembic · Qdrant · Redis 7 |
| **前端应用** | Next.js 16 (Turbopack) · React 19 · TypeScript · Tailwind CSS 4 · shadcn/ui · Zustand · Recharts · Tiptap |
| **可观测与运维** | Langfuse v4 · Structlog · Prometheus · Sentry · Docker Compose |

---

## 快速开始

### 环境要求

| 依赖 | 最低版本 | 说明 |
| :--- | :--- | :--- |
| **Python** | `3.12` | 强烈推荐使用 [`uv`](https://docs.astral.sh/uv/) 管理虚拟环境与依赖 |
| **Node.js / pnpm** | `Node 20+` / `pnpm 9+` | 用于运行 Next.js 前端与打包嵌入式浮窗 SDK |
| **Docker** | Docker Compose v2 | macOS 可使用 Docker Desktop 或 Colima |

### 1. 启动基础设施

```bash
# 启动核心依赖：PostgreSQL 16 + Redis 7 + Qdrant
docker compose -f docker/docker-compose.yml up -d postgres redis qdrant
```

> **提示**：
> - 如需启用本地完整的 **Langfuse v4** 链路追踪栈（UI 端口 `3001`），可直接运行 `docker compose -f docker/docker-compose.yml up -d`。
> - `docker/docker-compose.yml` 默认声明了 `external: true` 的持久化卷以保留本地历史数据；若是**全新机器首次启动**，请先创建对应卷（`docker volume create docker_pgdata docker_redis_data docker_kfagent_qdrant_data`），或将 `docker/docker-compose.yml` 中 `volumes` 下的 `external: true` 移除后再启动。

### 2. 配置环境变量

```bash
cp .env.example .env
cp web/.env.example web/.env.local
```

编辑 `.env`，至少配置以下关键项：

```env
# 1. 数据库连接（需与 docker-compose.yml 中的 PostgreSQL 凭据保持一致）
KF_AGENT_DATABASE_URL=postgresql+asyncpg://postgres:<password>@localhost:5432/kf_agent

# 2. 至少填写一个 LLM 密钥并设置默认模型（LiteLLM 统一路由）
KF_AGENT_DEFAULT_MODEL=deepseek/deepseek-chat
KF_AGENT_DEEPSEEK_API_KEY=sk-xxx
# 或使用通义千问 / OpenAI / Anthropic：
# KF_AGENT_DASHSCOPE_API_KEY=sk-xxx
# KF_AGENT_OPENAI_API_KEY=sk-xxx

# 3. 安全密钥（生产环境务必替换为强随机字符串）
KF_AGENT_AUTH_SECRET_KEY=replace-with-strong-random-secret
KF_AGENT_CUSTOMER_SESSION_SECRET=replace-with-another-random-secret
```

确认 `web/.env.local` 指向后端地址：

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
```

### 3. 安装依赖与初始化演示数据

```bash
# 安装后端依赖
uv sync

# 初始化表结构、内置 RBAC 角色权限与默认管理员（admin / KfAgent@2026）
uv run python scripts/bootstrap_admin.py

# （推荐）一键导入「栖光生活 LUMIHOME」全套演示数据
# 包含：3 个 AI 角色、3 套知识库与 FAQ、11 款 SKU 库存、模拟订单及示例 MCP 服务配置
uv run python scripts/reset_admin_data.py

# 若暂未配置 Embedding 密钥（离线/纯词法检索模式），可加 --no-index：
# uv run python scripts/reset_admin_data.py --no-index
```

### 4. 启动后端与前端服务

**启动后端（单进程开发模式，内置 Outbox 消费与 WebSocket 推送）：**

```bash
KF_AGENT_OUTBOX_INLINE_WORKER=true uv run uvicorn kf_agent.main:app --host 0.0.0.0 --port 8000 --reload
```

**启动前端：**

```bash
pnpm --dir web install
pnpm --dir web dev
```

### 5. 访问与推荐体验路线

| 入口 | 地址 | 说明 |
| :--- | :--- | :--- |
| **管理后台 & 经营驾驶舱** | http://localhost:3000/dashboard | 默认账号 `admin` / `KfAgent@2026`（上线前务必修改） |
| **人工客服实时工作台** | http://localhost:3000/workbench | 实时会话接待、抢接中断 AI、认领转接与工单流转 |
| **品牌演示商城（嵌入式浮窗）** | http://localhost:3000/support/demo | 沉浸式体验售前 / 售后 / VIP 三角色实时查库与查单 |
| **后端 API 文档（Swagger）** | http://localhost:8000/api/docs | OpenAPI 交互式接口调试 |
| **服务就绪探针** | http://localhost:8000/api/health/ready | 实时检查 PostgreSQL / Redis / Qdrant 连通性 |

> **3 分钟快速体验建议**：
> 1. 打开 [http://localhost:3000/support/demo](http://localhost:3000/support/demo)，点击页面上的快捷问题（如「对比 S1 与 Pro 咖啡机」「查燕麦白实时库存」），观察 AI 售前顾问如何结合知识库与 MCP 实时库存表作答。
> 2. 顶部切换至「**售后专家**」，复制页面中的模拟订单号查询物流轨迹，或输入「转人工」触发人工派单。
> 3. 打开 [http://localhost:3000/workbench](http://localhost:3000/workbench)，实时接管刚才的会话并查看右侧客户档案与 AI 执行记录。

---

## 集成指南

### 1. 两行 `<script>` 嵌入任意官网 / 独立站

构建并托管 `web/public/sdk/agent-desk-sdk.min.js` 后，在目标网站引入如下代码即可挂载客服浮窗：

```html
<script>
  window.AgentDeskConfig = {
    channelId: "web-presale",               // 后台「渠道接入」中配置的 ChannelID
    baseUrl: "https://support.example.com", // 前端站点地址
    apiBaseUrl: "https://api.example.com",  // 后端 API 地址（同域反代时可省略）
    title: "在线客服",
    subtitle: "7×24 小时 AI 顾问为您解答",
    language: "zh-CN",                      // zh-CN | en-US
    position: "right",                      // right | left
    themeColor: "#0f6cbd",
    width: "380px",

    // （可选）已登录会员身份透传：返回宿主系统签发的访客 JWT，AI 将自动识别客户订单
    // getUserToken: async () => await fetchMySiteUserJwt(),
  };
</script>
<script src="https://support.example.com/sdk/agent-desk-sdk.min.js" async></script>
```

**SDK 运行时控制 API（`window.AgentDeskWidget`）：**

| 方法 | 说明 |
| :--- | :--- |
| `AgentDeskWidget.open()` | 编程方式展开客服浮窗 |
| `AgentDeskWidget.close()` | 收起客服浮窗 |
| `AgentDeskWidget.mount(config)` | 动态更新配置并重新挂载（如切换渠道/主题色/用户身份） |
| `AgentDeskWidget.destroy()` | 卸载浮窗与事件监听 |
| `AgentDeskWidget.getChatUrl()` | 获取当前会话对应的独立聊天页 URL |

### 2. 接入自定义 MCP 业务系统

仓库自带参考实现 [`examples/mcp-server/server.py`](examples/mcp-server/server.py)，以标准 `stdio` 协议暴露 `lookup_order`、`check_inventory`、`lookup_shipping` 三个工具：

1. 进入管理后台 **AI 客服 → 业务系统对接（`/dashboard/mcp`）**，新建 MCP 服务：
   - **传输方式**：`stdio`（亦支持远程 HTTP/SSE MCP 服务）
   - **启动命令**：`<项目绝对路径>/.venv/bin/python`（注意使用虚拟环境 Python，确保已安装 `mcp` 包）
   - **参数**：`<项目绝对路径>/examples/mcp-server/server.py`
2. 点击 **测试连接** 与 **列出工具**，即可看到实时发现的工具列表与参数 Schema。
3. 前往 **AI 客服 → AI 客服角色（`/dashboard/ai-agents`）**，为指定角色勾选允许调用的 MCP 工具白名单并发布，即可在对话中自动触发。

### 3. 全渠道 Webhook 适配器一览

| 渠道 | Adapter 标识 | 签名校验机制 | 出站投递方式 |
| :--- | :--- | :--- | :--- |
| **官网 Web 浮窗** | `web` | 独立 Customer Session Token + Origin 策略 | SSE 流式 + WebSocket |
| **企业微信客服** | `wecom` / `wxwork_kf` | `msg_signature` SHA1 签名校验 | Outbox → 企业微信 Webhook |
| **Telegram** | `telegram` | `X-Telegram-Bot-Api-Secret-Token` | Outbox → Bot `sendMessage` API |
| **Slack** | `slack` | `X-Slack-Signature` HMAC-SHA256 | Outbox → Slack Webhook / Callback |
| **飞书 / Lark** | `lark` | `X-Lark-Signature` SHA256 | Outbox → 飞书 Webhook / Callback |
| **Discord** | `discord` | `X-Webhook-Secret` | Outbox → Discord Webhook |
| **Zalo OA** | `zalo` | `X-ZEvent-Signature` HMAC-SHA256 | Outbox → Zalo Callback |
| **邮件转工单** | `email` | `X-Webhook-Secret` | Outbox → 邮件中继网关 |

---

## 生产部署与运维

多副本生产环境建议拆分 **Web API / Outbox Worker / Cron** 三类进程，并通过 Redis 实现 WebSocket 跨实例广播与全局限流：

```bash
# 1. API 服务（关闭进程内 Outbox，开启 Redis WS 广播）
KF_AGENT_OUTBOX_INLINE_WORKER=false \
KF_AGENT_WS_REDIS_ENABLED=true \
uv run uvicorn kf_agent.main:app --host 0.0.0.0 --port 8000 --workers 4

# 2. 独立异步投递与坐席超时回收 Worker
uv run python -m kf_agent.worker

# 3. 定时巡检进程
uv run python -m kf_agent.cron
```

### 生产上线安全与运维清单

- **密钥隔离**：务必为 `KF_AGENT_AUTH_SECRET_KEY`（员工端）与 `KF_AGENT_CUSTOMER_SESSION_SECRET`（访客端）设置互不相同的强随机密钥，并修改默认管理员密码。
- **公网边界**：配置 `KF_AGENT_CORS_ALLOWED_ORIGINS` 为实际嵌入站点的白名单；若部署在 Nginx / Caddy / Cloudflare 后方，配置 `KF_AGENT_TRUSTED_PROXIES` CIDR 列表，确保限流与登录锁定准确识别客户端真实 IP。
- **iframe 策略**：按需设置 `KF_AGENT_SECURITY_FRAME_POLICY`（支持 `allow-all`、`sameorigin` 或指定合法父级域名列表）。
- **可观测与探针**：
  - Kubernetes / 负载均衡探针接入 `GET /api/health/ready`（探测 DB / Redis / Qdrant）。
  - 开启 `KF_AGENT_LOG_JSON=true` 接入 ELK / Loki 日志系统；配置 `KF_AGENT_METRICS_ENABLED=true` 与 `KF_AGENT_METRICS_TOKEN` 供 Prometheus 抓取 `/api/metrics`；按需配置 `KF_AGENT_SENTRY_DSN` 与 `KF_AGENT_LANGFUSE_*`。

---

## 目录结构

```text
kf-agent/
├── docs/images/            # README 产品界面截图资产
├── src/kf_agent/           # Python 后端源码
│   ├── agent/              # LangGraph 主循环、熔断器、HITL 检查点、技能注入、防幻觉校验
│   ├── api/                # REST 路由、WebSocket Hub、访客鉴权、健康探针、Prometheus 指标
│   ├── auth/               # RBAC 权限目录与角色守卫
│   ├── channels/           # 企微 / Telegram / Slack / 飞书 / Discord / Zalo / Email 适配器
│   ├── context/            # 上下文组装引擎（静态前缀 + 动态意图/记忆/证据后缀）
│   ├── cron/               # 定时巡检任务与调度器
│   ├── demo/               # 「栖光生活 LUMIHOME」演示目录与数据种子
│   ├── domain/             # 领域常量（如 ConversationStatus 唯一真相来源）
│   ├── infra/              # DB / Redis / Qdrant / Structlog 脱敏 / Langfuse / 限流
│   ├── intent/             # 意图识别与少样本召回
│   ├── knowledge/          # 文档切块、FAQ 匹配、Qdrant 检索、PG 词法降级与 Rerank
│   ├── llm/                # LiteLLM 统一网关与 SSE 流式事件
│   ├── mcp/                # MCP 客户端与动态工具发现
│   ├── memory/             # Mem0 客户长期记忆集成
│   ├── middleware/         # 双域鉴权、Redis 限流、CORS、安全头、PII 脱敏
│   ├── models/             # SQLAlchemy 2.0 ORM 模型
│   ├── outbox/             # 事务 Outbox 消费者与渠道投递处理器
│   ├── repositories/       # 数据访问层与消息投影
│   ├── services/           # 智能派单、超时回收、客户身份识别、会话与工单服务
│   ├── tools/              # PolicyGuard、ToolDispatcher、内置业务工具与审计写入
│   └── workflow/           # 有向无环图（DAG）工作流校验与执行器
├── web/                    # Next.js 16 前端（管理后台 + 人工工作台 + 演示商城 + 嵌入式 SDK）
├── alembic/                # 数据库迁移基线脚本
├── docker/                 # PostgreSQL / Redis / Qdrant / Langfuse v4 Docker Compose 编排
├── examples/mcp-server/    # 示例 stdio MCP 订单与物流服务
├── scripts/                # 管理员初始化、演示数据重置、权限同步、API 覆盖与 E2E 契约脚本
└── tests/                  # 单元测试与集成测试套件
```

---

## 开发与测试

```bash
# 后端测试
uv run pytest

# 后端代码检查与静态类型检查
uv run ruff check .
uv run mypy src

# 前端类型检查与 Lint
pnpm --dir web typecheck
pnpm --dir web lint

# 重新打包压缩嵌入式客服浮窗 SDK（输出至 web/public/sdk/agent-desk-sdk.min.js）
pnpm --dir web build:sdk
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
