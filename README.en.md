<div align="center">

# kf-agent

**Enterprise AI Customer Service & Human-in-the-Loop Support Platform**

[中文](README.md) | [English](README.en.md)

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)](https://nextjs.org/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.3+-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-Ready-6D28D9)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-amber.svg)](LICENSE)

</div>

---

## Overview

**kf-agent** is a self-hostable, full-stack AI customer service platform engineered for e-commerce brands, DTC storefronts, and SMB support teams. It closes the full operational loop: **pre-sale consultation & conversion, post-sale order/logistics lookup, strict policy guardrails, and seamless human agent takeover**.

Rather than a shallow LLM wrapper, kf-agent unifies agent orchestration (LangGraph + LiteLLM), RAG retrieval & reranking (Qdrant), real-time business system integration via **Model Context Protocol (MCP)**, transactional outbox delivery, and a real-time WebSocket agent workbench. It embeds into any website with two lines of `<script>` and ships with a complete demo storefront (**LUMIHOME**) and mock order/logistics MCP server.

---

## Key Features

### 1. Multi-Role AI Agents & Controlled Orchestration
- Configure multiple specialized AI agents (e.g., **Pre-Sale Advisor**, **After-Sales Specialist**, **VIP Concierge**), each bound to its own knowledge bases, FAQs, Skills/SOPs, workflows, and MCP tool allowlists.
- Powered by a **LangGraph** ReAct loop with per-turn step limits, cost caps, tool retries, circuit breakers, and **Human-in-the-Loop (HITL)** confirmation checkpoints for sensitive write actions.
- Unified **LiteLLM** gateway supporting DeepSeek, Qwen (DashScope), OpenAI, Anthropic, and any OpenAI-compatible provider.

### 2. Knowledge Base RAG & Long-Term Memory
- Vector retrieval via **Qdrant** with **Lexical / DashScope GTE Rerank**, supporting document chunking, exact FAQ matching, evidence token budgeting, and retrieval hit-rate analytics.
- Integrated **Mem0** long-term customer memory written asynchronously through the transactional outbox.

### 3. Live Business System Integration via MCP
- Built-in **Model Context Protocol (MCP)** client to connect directly to internal order, ERP, SKU inventory, shipping, or booking backends.
- Includes a ready-to-run reference MCP server (`examples/mcp-server/server.py`) demonstrating real-time SKU stock checks, order lookups, and shipment tracking.

### 4. Real-Time Agent Workbench & Executive Dashboard
- **Executive Cockpit (`/dashboard`)**: Live AI resolution rate, 7d/30d conversation trends, status distribution, knowledge hit rate, team load, and operational alerts.
- **Agent Workbench (`/workbench`)**: Real-time WebSocket messaging, one-click claim/transfer, customer CRM profiles, ticketing, quick replies, tags, smart routing strategies (`round_robin` / `least_active` / `skill`), and automatic timeout reclamation.
- **Embeddable Chat Widget SDK & Demo Storefront (`/support/demo`)**: Lightweight embeddable widget SDK plus the **LUMIHOME** showcase storefront, complete with multi-palette theming, light/dark mode, and `zh-CN` / `en-US` localization.

### 5. Production Security & Observability
- **Isolated Trust Domains**: Separate signing secrets for employee auth (JWT + RBAC + optional OIDC / WeCom SSO) and visitor sessions.
- **Public Ingress Hardening**: Redis-backed HTTP rate limiting (degrades gracefully to in-process counters rather than failing open), payload caps, upload extension allowlists, configurable CORS & CSP frame policies, and PII redaction.
- **Reliable Delivery & Telemetry**: Transactional Outbox worker (`kf_agent.worker`), scheduled cron runner (`kf_agent.cron`), structured logging (`structlog`), readiness probe (`/api/health/ready`), Prometheus metrics (`/api/metrics`), Sentry, and Langfuse tracing.

---

## Architecture

```mermaid
flowchart LR
    subgraph Client["Clients & Embeds"]
        Widget["Embeddable Chat Widget SDK\n(/support/demo)"]
        Admin["Admin Dashboard & Cockpit\n(/dashboard)"]
        Workbench["Human Agent Workbench\n(/workbench)"]
    end

    subgraph Backend["FastAPI Backend (kf_agent)"]
        API["REST API & WebSocket Hub\n(Auth / Rate Limit / Security Headers)"]
        Agent["LangGraph Agent Engine\n(Intent / RAG / Guardrails / HITL)"]
        Worker["Outbox Worker & Cron\n(Delivery / Memory / Timeout Sweep)"]
    end

    subgraph Infra["Infrastructure & External Services"]
        PG[(PostgreSQL 16)]
        Redis[(Redis 7)]
        Qdrant[(Qdrant Vector DB)]
        LLM["LiteLLM Gateway\n(DeepSeek / Qwen / OpenAI)"]
        MCP["MCP Business Systems\n(Orders / Inventory / Logistics)"]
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

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend** | Python 3.12 · FastAPI · Uvicorn · Pydantic v2 |
| **AI & Agents** | LangGraph · LiteLLM · Mem0 · MCP (`mcp>=1.0`) |
| **Data & Caching** | PostgreSQL 16 · SQLAlchemy 2.0 (asyncpg) · Alembic · Qdrant · Redis 7 |
| **Frontend** | Next.js 16 (Turbopack) · React 19 · TypeScript · Tailwind CSS 4 · shadcn/ui · Zustand · Recharts |
| **Observability & Ops** | Langfuse · Structlog · Prometheus · Sentry · Docker Compose |

---

## Quick Start

### Prerequisites
- Python `3.12` (`uv` recommended)
- Node.js `20+` and `pnpm`
- Docker & Docker Compose (or Colima)

### 1. Start Infrastructure

```bash
# Start core services (PostgreSQL, Redis, Qdrant)
docker compose -f docker/docker-compose.yml up -d postgres redis qdrant
```

> To include the full local Langfuse v4 tracing stack (`http://localhost:3001`), run `docker compose -f docker/docker-compose.yml up -d`.

### 2. Configure Environment Variables

```bash
cp .env.example .env
cp web/.env.example web/.env.local
```

Update `.env` with:
- `KF_AGENT_DATABASE_URL` matching your PostgreSQL instance
- At least one LLM API key (`KF_AGENT_DEEPSEEK_API_KEY`, `KF_AGENT_OPENAI_API_KEY`, or `KF_AGENT_DASHSCOPE_API_KEY`) and `KF_AGENT_DEFAULT_MODEL`
- Strong random secrets for `KF_AGENT_AUTH_SECRET_KEY` and `KF_AGENT_CUSTOMER_SESSION_SECRET`

Update `web/.env.local`:
```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
```

### 3. Install Dependencies & Bootstrap Database

```bash
# Install Python dependencies
uv sync

# Create schema, built-in roles, permissions, and default admin (admin / KfAgent@2026)
uv run python scripts/bootstrap_admin.py

# (Optional) Seed the full LUMIHOME e-commerce demo (KBs, MCP tools, 3 AI roles)
uv run python scripts/reset_admin_data.py
# Offline / skip vector indexing:
# uv run python scripts/reset_admin_data.py --no-index
```

### 4. Run Backend & Frontend

**Backend (single-process dev mode with inline Outbox worker & WebSocket push):**

```bash
KF_AGENT_OUTBOX_INLINE_WORKER=true uv run uvicorn kf_agent.main:app --host 0.0.0.0 --port 8000 --reload
```

> For multi-replica production deployments, keep `KF_AGENT_OUTBOX_INLINE_WORKER=false`, enable `KF_AGENT_WS_REDIS_ENABLED=true`, and run background workers separately:
> ```bash
> uv run python -m kf_agent.worker   # Outbox delivery & assignment timeout sweep
> uv run python -m kf_agent.cron     # Scheduled maintenance jobs
> ```

**Frontend:**

```bash
pnpm --dir web install
pnpm --dir web dev
```

### 5. Access the Platform

| Surface / Endpoint | URL | Notes |
| :--- | :--- | :--- |
| **Admin Dashboard & Cockpit** | http://localhost:3000/dashboard | Default login: `admin` / `KfAgent@2026` (change before production) |
| **Human Agent Workbench** | http://localhost:3000/workbench | Live chat takeover, CRM sidebar, and tickets |
| **Demo Storefront & Widget** | http://localhost:3000/support/demo | Interactive Pre-Sale / After-Sales / VIP sandbox |
| **OpenAPI Docs (Swagger)** | http://localhost:8000/api/docs | Interactive backend API documentation |
| **Readiness Probe** | http://localhost:8000/api/health/ready | Live DB / Redis / Qdrant health status |

---

## Project Structure

```text
kf-agent/
├── src/kf_agent/           # Python backend package
│   ├── agent/              # LangGraph loop, circuit breaker, HITL checkpoints, skills, validation
│   ├── api/                # REST endpoints, WebSocket hub, visitor auth, health & metrics
│   ├── auth/               # RBAC permission catalog and guards
│   ├── channels/           # External channel adapters
│   ├── cron/               # Periodic job scheduler & outbox inspection
│   ├── demo/               # Demo data seeding & LUMIHOME catalog
│   ├── infra/              # DB, Redis, Qdrant, PII logging, rate limiting, Langfuse
│   ├── intent/             # Intent recognition & few-shot retrieval
│   ├── knowledge/          # Chunking, FAQ, vector retrieval & reranking
│   ├── llm/                # LiteLLM gateway & streaming events
│   ├── mcp/                # MCP client & dynamic tool discovery
│   ├── memory/             # Mem0 long-term memory integration
│   ├── middleware/         # Auth, rate limit, CORS, security headers, PII redaction
│   ├── models/             # SQLAlchemy 2.0 ORM models
│   ├── outbox/             # Transactional outbox worker & handlers
│   ├── repositories/       # Data access layer & message projections
│   ├── services/           # Assignment routing, customer identity, conversation & ticket services
│   ├── tools/              # Tool dispatcher & built-in tools
│   └── workflow/           # Workflow execution engine
├── web/                    # Next.js 16 frontend (Admin + Workbench + Chat Widget + SDK)
├── alembic/                # Single-tenant database baseline migration
├── docker/                 # Docker Compose stack (PostgreSQL, Redis, Qdrant, Langfuse)
├── examples/mcp-server/    # Sample stdio MCP server for order & shipping lookups
├── scripts/                # Admin bootstrap, demo reset, permission sync & contract checks
└── tests/                  # Unit & integration test suites
```

---

## Development & Testing

```bash
# Backend unit tests
uv run pytest

# Backend linting & type checking
uv run ruff check .
uv run mypy src

# Frontend typecheck & lint
pnpm --dir web typecheck
pnpm --dir web lint

# Rebuild embeddable widget SDK (outputs web/public/sdk/agent-desk-sdk.min.js)
pnpm --dir web build:sdk
```

---

## License

Licensed under the [MIT License](LICENSE).
