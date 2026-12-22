<div align="center">

# kf-agent

**Full-Stack Enterprise AI Customer Service & Human-in-the-Loop Support Platform**

[中文](README.md) | [English](README.en.md)

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.3+-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-Ready-6D28D9)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

[Key Features](#key-features) · [Screenshots](#screenshots) · [Architecture](#architecture) · [Core Workflows](#core-workflows) · [Quick Start](#quick-start) · [Integration Guides](#integration-guides) · [Production Ops](#production-deployment--operations)

</div>

<p align="center">
  <img src="docs/images/demo-storefront.png" alt="LUMIHOME Demo Storefront with Embeddable AI Chat Widget" width="100%" />
</p>

---

## Overview

**kf-agent** is a self-hostable, full-stack AI customer service and human-in-the-loop (HITL) support platform built for e-commerce brands, DTC storefronts, and enterprise support teams. It closes the complete operational loop: **pre-sale consultation & conversion → post-sale order/logistics lookup → strict policy guardrails → seamless human agent takeover**.

Rather than a shallow prompt wrapper, kf-agent unifies controlled agent orchestration (**LangGraph + LiteLLM**), hybrid knowledge RAG & reranking (**Qdrant + Rerank**), live business backend connectivity via **Model Context Protocol (MCP)**, transactional outbox delivery (**PostgreSQL + Worker**), and a real-time **WebSocket** agent workbench:

- **Two-line `<script>` Embed**: Ships with a lightweight minified widget SDK (`agent-desk-sdk.min.js`), responsive across desktop and mobile, supporting both anonymous visitors and host-authenticated JWT user identity pass-through.
- **Ready-to-Run Demo Storefront**: Includes the **LUMIHOME** smart home appliance showcase storefront with 11 synced SKUs, realistic orders/shipments, and a reference MCP server so you can test Pre-Sale, After-Sales, and VIP AI agents out of the box.
- **Omnichannel Ready**: Beyond the web widget, includes built-in webhook adapters for WeCom, Telegram, Slack, Lark/Feishu, Discord, Zalo, and Email-to-Ticket.

---

## Key Features

| Domain | Capabilities |
| :--- | :--- |
| **Multi-Role AI Agents** | Configure independent AI personas (**Pre-Sale Advisor**, **After-Sales Specialist**, **VIP Concierge**), each bound to its own knowledge bases, FAQs, Skills/SOPs, DAG workflows, and MCP tool allowlists, with revision publishing. |
| **Controlled LangGraph Loop** | Powered by **LangGraph StateGraph** with per-turn step caps, cost ceilings, dual circuit breakers (LLM & tools), idempotent tool execution, `[KB-id]` citation hallucination veto gates, and **HITL confirmation checkpoints** for write tools. |
| **Hybrid RAG & Memory** | **Qdrant** vector search with automatic **PostgreSQL lexical fallback**, **Lexical / DashScope GTE Rerank**, exact FAQ matching, token budgeting, and asynchronous **Mem0** long-term customer memory writes. |
| **MCP System Integration** | Built-in **Model Context Protocol (MCP)** client with dynamic tool discovery. External MCP tools and built-in tools pass through the same `PolicyGuard`, redaction, audit, and confirmation pipeline. |
| **Real-Time Workbench & Cockpit** | **Executive Cockpit** tracks AI resolution rate, 7d/30d conversation trends, status breakdown, and SLA alerts. **Agent Workbench** supports live WebSocket chat, agent preemption (immediately interrupts in-flight AI turns), `round_robin` / `least_active` / `skill` routing, shift schedules, timeout reclamation, CRM sidebar, and ticketing. |
| **Production Security & Telemetry** | **Dual trust domains** separating employee auth (JWT + RBAC + optional OIDC / WeCom SSO) from visitor sessions; Redis-backed rate limiting (degrades to in-process counters, never fails open), PII redaction, structured logging, `/api/health/ready`, Prometheus `/api/metrics`, Sentry, and Langfuse v4 tracing. |

---

## Screenshots

### 1. Executive Cockpit (`/dashboard`)

Live overview of AI participation ratio, daily conversation volume, active & unassigned queues, online agent capacity, 7d/30d trends, and status distribution.

<p align="center">
  <img src="docs/images/dashboard-overview.png" alt="Executive Cockpit Dashboard" width="100%" />
</p>

### 2. Real-Time Human Agent Workbench (`/workbench`)

Three-pane live desk: filterable queue on the left, live conversation stream in the center (rendering Markdown tables and real-time SKU/order lookups with one-click takeover), and customer CRM profile, linked tickets, tags, and AI execution audit trail on the right.

<p align="center">
  <img src="docs/images/workbench.png" alt="Human Agent Workbench" width="100%" />
</p>

### 3. Demo Storefront & Embeddable Widget (Desktop & Mobile)

The bundled **LUMIHOME** demo storefront (`/support/demo`) lets you switch between **Pre-Sale**, **After-Sales**, and **VIP** channels, palettes, and light/dark themes across desktop and mobile viewports.

<table>
  <tr>
    <td width="72%" align="center">
      <img src="docs/images/demo-storefront.png" alt="Desktop Demo Storefront with Chat Widget" width="100%" />
      <br /><sub><b>Desktop</b>: Storefront + expanded embeddable AI chat widget</sub>
    </td>
    <td width="28%" align="center">
      <img src="docs/images/demo-mobile.png" alt="Mobile Demo Storefront" width="100%" />
      <br /><sub><b>Mobile</b>: 390×844 responsive storefront & floating launcher</sub>
    </td>
  </tr>
</table>

### 4. Admin Console: Multi-Role Agents, MCP & Channels

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/ai-agents.png" alt="Multi-Role AI Agent Management" width="100%" />
      <br /><sub><b>AI Agents (/dashboard/ai-agents)</b>: Bind models, Skills/SOPs, and MCP tools per role</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/mcp-integrations.png" alt="MCP Business System Integration" width="100%" />
      <br /><sub><b>MCP Integrations (/dashboard/mcp)</b>: Live connection testing and dynamic tool discovery</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/images/channels.png" alt="Channel Routing Management" width="78%" />
      <br /><sub><b>Channels (/dashboard/channels)</b>: Route web & external channels to dedicated AI agents</sub>
    </td>
  </tr>
</table>

---

## Architecture

```mermaid
flowchart TB
    subgraph Client["Clients & Omnichannel Ingress"]
        direction LR
        Widget["Embeddable Chat Widget SDK\n(agent-desk-sdk.min.js)"]
        Demo["LUMIHOME Demo Storefront\n(/support/demo)"]
        Admin["Admin Dashboard & Cockpit\n(/dashboard)"]
        Workbench["Human Agent Workbench\n(/workbench)"]
        ExtChannels["External Webhooks\n(WeCom / Telegram / Slack / Lark / Discord / Zalo / Email)"]
    end

    subgraph Gateway["FastAPI API & Real-Time Layer (kf_agent.api / middleware)"]
        direction LR
        REST["REST API\n(Employee JWT+RBAC / Visitor Session Isolation)"]
        WSHub["WebSocket Hub\n(Redis Pub/Sub Multi-Replica Broadcast)"]
        GuardMW["Public Ingress Middleware\n(Redis Rate Limit / CORS / Security Headers / PII)"]
    end

    subgraph Core["Agent Orchestration & Domain Services"]
        direction LR
        Graph["LangGraph ReAct Engine\n(Intent / Context Engine / Circuit Breakers / Cost Cap)"]
        RAG["Hybrid RAG Engine\n(FAQ / Qdrant Vector / PG Lexical Fallback / Rerank)"]
        ToolGov["Tool Governance\n(PolicyGuard / ToolDispatcher / HITL Checkpoints)"]
        Workflow["DAG Workflow & Skills\n(SOP Injection / Directed Acyclic Graph Executor)"]
        Routing["Human Routing & Reclamation\n(Round-Robin / Least-Active / Skill / Shift Fallback)"]
    end

    subgraph Async["Reliable Async & Scheduled Jobs"]
        direction LR
        Worker["Outbox Worker\n(kf_agent.worker: Channel Push / Mem0 / Timeout Sweep)"]
        Cron["Cron Scheduler\n(kf_agent.cron: Periodic Maintenance)"]
    end

    subgraph Infra["Infrastructure & External Providers"]
        direction LR
        PG[("PostgreSQL 16\n(Core Data / Outbox / Chunks)")]
        Redis[("Redis 7\n(Rate Limit / WS PubSub / Cache)")]
        Qdrant[("Qdrant\n(Vector Index)")]
        LLM["LiteLLM Gateway\n(DeepSeek / Qwen / OpenAI / Anthropic)"]
        MCP["MCP Business Systems\n(Orders / Inventory / Shipping / ERP)"]
        Mem0["Mem0 Long-Term Memory"]
        Obs["Observability Stack\n(Langfuse v4 / Prometheus / Sentry / Structlog)"]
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

## Core Workflows

### 1. LangGraph ReAct Turn Execution (Governance, HITL & Anti-Hallucination)

Every turn executes on a deterministic `StateGraph`. Models **propose** actions but never cause side effects directly: all tool invocations are mediated by `PolicyGuard` and `ToolDispatcher`, and if a human agent claims the chat mid-turn, execution stops immediately as `TERMINAL_INTERRUPTED`.

```mermaid
flowchart TD
    Start(["Visitor Message Received"]) --> Prepare["prepare_turn\nIntent Classification · Managed Prompt · Context/RAG/Skills"]
    Prepare --> CheckPre{"Preempted by Human Agent?"}
    CheckPre -- "Yes" --> Interrupted(["TERMINAL_INTERRUPTED\nDiscard AI Turn Output"])
    CheckPre -- "No" --> LLM["call_llm\nCircuit Breaker & Cost Ceiling Check -> LiteLLM"]

    LLM --> Route{"route Conditional Edge"}
    Route -- "Circuit Open / Cost Cap /\nHandoff or Complaint Intent /\nHANDOFF: Prefix" --> Handoff(["TERMINAL_HANDOFF\nTrigger Smart Human Routing"])
    Route -- "Tool Calls Pending\n& Steps < Max" --> Tools["execute_tools\nPolicyGuard -> Idempotent ToolDispatcher\n(Built-in & MCP Tools)"]
    Route -- "Max Steps Exceeded\nor Malformed Call" --> Fallback(["TERMINAL_FALLBACK\nSafe Fallback + Offer Human"])
    Route -- "Final Text Reply" --> Validate["validate_output\nVerify [KB-id] Citations Against Retrieved Evidence"]

    Tools --> ToolState{"Execution Outcome"}
    ToolState -- "Write Tool Needs Approval\n(STATUS_CONFIRM)" --> HITL(["TERMINAL_HITL\nPersist Checkpoint & Pause"])
    ToolState -- "Tool Requests Handoff" --> Handoff
    ToolState -- "Append Tool Result" --> CheckPre

    Validate -- "Valid" --> Reply(["TERMINAL_REPLY\nPersist & Stream via SSE / WS / Outbox"])
    Validate -- "Citation Hallucination\n(Hard Veto)" --> Fallback
```

### 2. Conversation State Machine & Human Routing Lifecycle

`ConversationStatus` serves as the single source of truth across backend and frontend, combined with team shift schedules, routing strategies, and automatic timeout reclamation so no customer conversation is ever stranded.

```mermaid
stateDiagram-v2
    [*] --> AI_SERVING: Visitor Starts Chat (status = 1 / AI Serving)

    AI_SERVING --> PENDING: Handoff Request / Complaint / Circuit Open (status = 2 / Pending)
    AI_SERVING --> ACTIVE: Human Agent Claims Live Chat (Interrupts In-Flight AI)
    AI_SERVING --> CLOSED: Resolved or Auto-Closed (status = 4 / Closed)

    PENDING --> ACTIVE: Auto-Routed (round_robin / least_active / skill) or Manual Claim (status = 3)
    PENDING --> PENDING: Off-Hours Fallback -> Queue / Ticket / Offline Message
    PENDING --> CLOSED: Visitor Cancels or Timeout Close

    ACTIVE --> PENDING: Agent Timeout Reclaimed (sweep_assignment_timeouts) or Team Transfer
    ACTIVE --> AI_SERVING: Handed Back to AI
    ACTIVE --> CLOSED: Agent Resolves & Closes (status = 4 / Closed)

    CLOSED --> [*]
```

### 3. Hybrid Knowledge RAG & Graceful Degradation Pipeline

Retrieval prioritizes **availability over perfection**: if embedding credentials are absent or Qdrant is unreachable, the pipeline automatically trips a process-level fallback to PostgreSQL lexical search without breaking customer replies.

```mermaid
flowchart LR
    subgraph Ingest["Ingestion Pipeline"]
        Doc["Upload Docs / FAQs"] --> Chunk["Paragraph-Boundary Chunking\n(500 chars / 60 overlap)"]
        Chunk --> PGChunk[("PostgreSQL\nt_knowledge_chunk")]
        Chunk --> Embed["LiteLLM Batch Embeddings"]
        Embed --> QdrantUpsert[("Qdrant Upsert\nknowledge_chunks")]
    end

    subgraph Query["Online Retrieval Pipeline"]
        UserQ["Customer Query"] --> FAQ["Exact FAQ Matching"]
        UserQ --> VecCheck{"Embedding & Qdrant Healthy?"}
        VecCheck -- "Yes" --> QdrantSearch["Qdrant Vector Search"]
        VecCheck -- "No / Tripped" --> LexFallback["Graceful Fallback\nPostgreSQL Lexical Search"]
        FAQ & QdrantSearch & LexFallback --> Rerank["Reranking\n(Lexical / DashScope GTE)"]
        Rerank --> Budget["Token Budget Trim & Dedupe"]
        Budget --> Inject["Inject [KB-id] Grounded Evidence\ninto Agent Context"]
    end
```

### 4. Omnichannel Messaging & Transactional Outbox Delivery

```mermaid
sequenceDiagram
    autonumber
    participant Ext as External Channel / Web Widget
    participant API as FastAPI Ingress (api/third & api/message)
    participant Agent as LangGraph Agent Engine
    participant PG as PostgreSQL (Tables + Outbox)
    participant Worker as Outbox Worker (kf_agent.worker)
    participant Mem0 as Mem0 Long-Term Memory

    Ext->>API: Webhook Event / Chat Message
    API->>API: Verify Signature + Normalize InboundMessage + Deduplicate
    API->>PG: Persist Visitor Message
    API->>Agent: Run ReAct Turn (RAG + MCP Tools)
    Agent-->>API: Reply Text or Handoff Decision
    API->>PG: Single Transaction: Persist Reply + Outbox Push + Memory Event
    API-->>Ext: Web via SSE/WS Stream; External Webhooks Fast ACK

    loop Async Polling Worker
        Worker->>PG: Claim Pending Outbox Events
        Worker->>Ext: Deliver Formatted Payload via Channel Adapter
        alt Delivered / 4xx / No Outbound Config
            Worker->>PG: Mark Complete (Prevents Dead-Letter Flooding)
        else Network Error or 5xx
            Worker->>PG: Exponential Backoff Retry
        end
        Worker->>Mem0: Async Cold-Write Customer Memory
    end
```

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend** | Python 3.12 · FastAPI · Uvicorn · Pydantic v2 · Pydantic Settings |
| **AI & Agents** | LangGraph 0.3+ · LiteLLM · MCP (`mcp>=1.0`) · Mem0 |
| **Data & Caching** | PostgreSQL 16 · SQLAlchemy 2.0 (`asyncpg`) · Alembic · Qdrant · Redis 7 |
| **Frontend** | Next.js 16 (Turbopack) · React 19 · TypeScript · Tailwind CSS 4 · shadcn/ui · Zustand · Recharts · Tiptap |
| **Observability & Ops** | Langfuse v4 · Structlog · Prometheus · Sentry · Docker Compose |

---

## Quick Start

### Prerequisites

| Tool | Version | Notes |
| :--- | :--- | :--- |
| **Python** | `3.12` | [`uv`](https://docs.astral.sh/uv/) strongly recommended |
| **Node.js / pnpm** | `Node 20+` / `pnpm 9+` | Runs Next.js frontend and builds the widget SDK |
| **Docker** | Docker Compose v2 | Docker Desktop or Colima on macOS |

### 1. Start Infrastructure

```bash
# Start core services: PostgreSQL 16, Redis 7, and Qdrant
docker compose -f docker/docker-compose.yml up -d postgres redis qdrant
```

> **Notes**:
> - To also start the local **Langfuse v4** tracing stack (`http://localhost:3001`), run `docker compose -f docker/docker-compose.yml up -d`.
> - `docker/docker-compose.yml` uses `external: true` named volumes to preserve existing local data. On a **fresh machine**, pre-create the volumes (`docker volume create docker_pgdata docker_redis_data docker_kfagent_qdrant_data`) or remove `external: true` under `volumes:`.

### 2. Configure Environment Variables

```bash
cp .env.example .env
cp web/.env.example web/.env.local
```

Update `.env` with at least:

```env
# 1. PostgreSQL DSN matching your docker-compose credentials
KF_AGENT_DATABASE_URL=postgresql+asyncpg://postgres:<password>@localhost:5432/kf_agent

# 2. At least one LLM provider API key and default model
KF_AGENT_DEFAULT_MODEL=deepseek/deepseek-chat
KF_AGENT_DEEPSEEK_API_KEY=sk-xxx
# Or DashScope / OpenAI / Anthropic:
# KF_AGENT_DASHSCOPE_API_KEY=sk-xxx
# KF_AGENT_OPENAI_API_KEY=sk-xxx

# 3. Distinct signing secrets (replace with strong random values in production)
KF_AGENT_AUTH_SECRET_KEY=replace-with-strong-random-secret
KF_AGENT_CUSTOMER_SESSION_SECRET=replace-with-another-random-secret
```

Verify `web/.env.local`:

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
```

### 3. Install Dependencies & Seed Demo Data

```bash
# Install backend dependencies
uv sync

# Create schema, built-in RBAC roles/permissions, and default admin (admin / KfAgent@2026)
uv run python scripts/bootstrap_admin.py

# (Recommended) Seed the complete LUMIHOME e-commerce demo
# Includes 3 AI agents, 3 KBs + FAQs, 11 SKUs, demo orders, and MCP server registration
uv run python scripts/reset_admin_data.py

# Offline / skip vector indexing (uses PostgreSQL lexical fallback):
# uv run python scripts/reset_admin_data.py --no-index
```

### 4. Start Backend & Frontend

**Backend (single-process dev mode with inline Outbox worker & WebSocket push):**

```bash
KF_AGENT_OUTBOX_INLINE_WORKER=true uv run uvicorn kf_agent.main:app --host 0.0.0.0 --port 8000 --reload
```

**Frontend:**

```bash
pnpm --dir web install
pnpm --dir web dev
```

### 5. Access & 3-Minute Walkthrough

| Surface / Endpoint | URL | Notes |
| :--- | :--- | :--- |
| **Admin Dashboard & Cockpit** | http://localhost:3000/dashboard | Default login: `admin` / `KfAgent@2026` (change before production) |
| **Human Agent Workbench** | http://localhost:3000/workbench | Live chat takeover, CRM panel, tickets & AI audit log |
| **Demo Storefront & Widget** | http://localhost:3000/support/demo | Interactive Pre-Sale / After-Sales / VIP sandbox |
| **OpenAPI Docs (Swagger)** | http://localhost:8000/api/docs | Interactive backend API documentation |
| **Readiness Probe** | http://localhost:8000/api/health/ready | Live DB / Redis / Qdrant health checks |

> **Suggested 3-Minute Tour**:
> 1. Visit [http://localhost:3000/support/demo](http://localhost:3000/support/demo) and click a preset prompt (e.g., compare Barista S1 vs. Pro, or check real-time stock for `LH-CF-203`) to watch RAG + MCP work together.
> 2. Switch to **After-Sales** in the top sandbox bar, query a demo order's shipment tracking, or request a human agent.
> 3. Open [http://localhost:3000/workbench](http://localhost:3000/workbench) to claim the live conversation and inspect customer context and AI execution records.

---

## Integration Guides

### 1. Embed the Chat Widget in Two Lines of HTML

After building and serving `web/public/sdk/agent-desk-sdk.min.js`, add this snippet to any website:

```html
<script>
  window.AgentDeskConfig = {
    channelId: "web-presale",               // ChannelID configured in /dashboard/channels
    baseUrl: "https://support.example.com", // Frontend origin
    apiBaseUrl: "https://api.example.com",  // Backend API origin (optional if same-origin proxied)
    title: "Support",
    subtitle: "24/7 AI Concierge",
    language: "en-US",                      // zh-CN | en-US
    position: "right",                      // right | left
    themeColor: "#0f6cbd",
    width: "380px",

    // (Optional) Pass signed host user JWT so AI automatically resolves customer orders
    // getUserToken: async () => await fetchMySiteUserJwt(),
  };
</script>
<script src="https://support.example.com/sdk/agent-desk-sdk.min.js" async></script>
```

**Runtime JavaScript API (`window.AgentDeskWidget`):**

| Method | Description |
| :--- | :--- |
| `AgentDeskWidget.open()` | Programmatically open the chat widget |
| `AgentDeskWidget.close()` | Minimize/close the widget |
| `AgentDeskWidget.mount(config)` | Re-mount with updated channel, theme, or user identity |
| `AgentDeskWidget.destroy()` | Unmount the widget and detach event listeners |
| `AgentDeskWidget.getChatUrl()` | Resolve the standalone chat page URL for the current session |

### 2. Connect a Custom MCP Business Backend

See the bundled reference implementation at [`examples/mcp-server/server.py`](examples/mcp-server/server.py), which exposes `lookup_order`, `check_inventory`, and `lookup_shipping` over `stdio`:

1. Navigate to **AI Agents → Business Integrations (`/dashboard/mcp`)** and register an MCP server:
   - **Transport**: `stdio` (remote HTTP/SSE MCP servers are also supported)
   - **Command**: `<repo-abs-path>/.venv/bin/python` (use the venv Python so `mcp` is importable)
   - **Args**: `<repo-abs-path>/examples/mcp-server/server.py`
2. Click **Test Connection** and **List Tools** to verify live tool discovery.
3. Open **AI Agents (`/dashboard/ai-agents`)**, enable the desired MCP tools in the agent's allowlist, and publish.

### 3. Supported Omnichannel Webhook Adapters

| Channel | Adapter Key | Verification Mechanism | Outbound Delivery |
| :--- | :--- | :--- | :--- |
| **Web Widget** | `web` | Dedicated Customer Session Token + Origin Policy | SSE Streaming + WebSocket |
| **WeCom Customer Service** | `wecom` / `wxwork_kf` | `msg_signature` SHA1 | Outbox → WeCom Webhook |
| **Telegram** | `telegram` | `X-Telegram-Bot-Api-Secret-Token` | Outbox → Bot `sendMessage` API |
| **Slack** | `slack` | `X-Slack-Signature` HMAC-SHA256 | Outbox → Slack Webhook / Callback |
| **Lark / Feishu** | `lark` | `X-Lark-Signature` SHA256 | Outbox → Lark Webhook / Callback |
| **Discord** | `discord` | `X-Webhook-Secret` | Outbox → Discord Webhook |
| **Zalo OA** | `zalo` | `X-ZEvent-Signature` HMAC-SHA256 | Outbox → Zalo Callback |
| **Email-to-Ticket** | `email` | `X-Webhook-Secret` | Outbox → Email Relay Webhook |

---

## Production Deployment & Operations

For multi-replica production deployments, split **API**, **Outbox Worker**, and **Cron** processes and enable Redis Pub/Sub for cross-instance WebSocket fan-out:

```bash
# 1. API workers (disable inline outbox, enable Redis WS pub/sub)
KF_AGENT_OUTBOX_INLINE_WORKER=false \
KF_AGENT_WS_REDIS_ENABLED=true \
uv run uvicorn kf_agent.main:app --host 0.0.0.0 --port 8000 --workers 4

# 2. Outbox delivery & assignment timeout sweep worker
uv run python -m kf_agent.worker

# 3. Scheduled maintenance cron runner
uv run python -m kf_agent.cron
```

### Production Checklist

- **Isolated Secrets**: Use distinct, strong random values for `KF_AGENT_AUTH_SECRET_KEY` and `KF_AGENT_CUSTOMER_SESSION_SECRET`, and rotate the default `admin` password immediately.
- **Ingress & Proxy**: Set `KF_AGENT_CORS_ALLOWED_ORIGINS` to your production embedding origins; when behind Nginx/Caddy/Cloudflare, configure `KF_AGENT_TRUSTED_PROXIES` CIDRs so rate limiting and login lockout use the real client IP.
- **Frame Policy**: Restrict `KF_AGENT_SECURITY_FRAME_POLICY` (`allow-all`, `sameorigin`, or explicit allowed parent origins).
- **Observability & Probes**: Point orchestrator readiness checks at `GET /api/health/ready`; enable `KF_AGENT_LOG_JSON=true` for log shippers, `KF_AGENT_METRICS_ENABLED=true` + `KF_AGENT_METRICS_TOKEN` for Prometheus `/api/metrics`, and optionally configure `KF_AGENT_SENTRY_DSN` and `KF_AGENT_LANGFUSE_*`.

---

## Project Structure

```text
kf-agent/
├── docs/images/            # README UI screenshots
├── src/kf_agent/           # Python backend package
│   ├── agent/              # LangGraph loop, circuit breakers, HITL checkpoints, skills, validation
│   ├── api/                # REST routes, WebSocket hub, visitor auth, health & Prometheus metrics
│   ├── auth/               # RBAC permission catalog and guards
│   ├── channels/           # WeCom / Telegram / Slack / Lark / Discord / Zalo / Email adapters
│   ├── context/            # Context engine (static prefix + dynamic intent/memory/evidence suffix)
│   ├── cron/               # Periodic job scheduler & outbox inspection
│   ├── demo/               # LUMIHOME demo catalog and seed data
│   ├── domain/             # Shared domain constants (e.g., ConversationStatus)
│   ├── infra/              # DB, Redis, Qdrant, PII-safe logging, Langfuse, rate limiter
│   ├── intent/             # Intent recognition & few-shot retrieval
│   ├── knowledge/          # Chunking, FAQ matching, Qdrant search, PG lexical fallback & reranking
│   ├── llm/                # LiteLLM gateway & SSE streaming events
│   ├── mcp/                # MCP client & dynamic tool discovery
│   ├── memory/             # Mem0 long-term memory integration
│   ├── middleware/         # Dual-domain auth, rate limiting, CORS, security headers, PII redaction
│   ├── models/             # SQLAlchemy 2.0 ORM models
│   ├── outbox/             # Transactional outbox consumer & channel delivery handlers
│   ├── repositories/       # Data access layer & message projections
│   ├── services/           # Smart routing, timeout sweep, customer identity, conversation & tickets
│   ├── tools/              # PolicyGuard, ToolDispatcher, built-in tools & audit writer
│   └── workflow/           # DAG workflow validator and executor
├── web/                    # Next.js 16 frontend (Admin + Workbench + Demo Storefront + Widget SDK)
├── alembic/                # Database baseline migrations
├── docker/                 # PostgreSQL, Redis, Qdrant, and Langfuse v4 Docker Compose stack
├── examples/mcp-server/    # Sample stdio MCP server for orders, inventory & shipping
├── scripts/                # Admin bootstrap, demo reset, permission sync, coverage & E2E contracts
└── tests/                  # Unit & integration test suites
```

---

## Development & Testing

```bash
# Backend unit tests
uv run pytest

# Backend linting & static type checking
uv run ruff check .
uv run mypy src

# Frontend typecheck & lint
pnpm --dir web typecheck
pnpm --dir web lint

# Rebuild minified embeddable widget SDK (outputs web/public/sdk/agent-desk-sdk.min.js)
pnpm --dir web build:sdk
```

---

## License

Licensed under the [MIT License](LICENSE).
