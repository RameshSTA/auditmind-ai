<div align="center">
  <img src="https://capsule-render.vercel.app/api?type=waving&color=gradient&customColorList=6,11,20&height=200&section=header&text=Evidline&fontSize=52&fontColor=ffffff&animation=fadeIn&fontAlignY=38&desc=Every%20transaction%20tested.%20Every%20finding%20cited.&descAlignY=60&descSize=18&descColor=cccccc" width="100%"/>
</div>

<div align="center">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&size=18&duration=3000&pause=800&color=1A7A8C&center=true&vCenter=true&width=760&lines=Hybrid+RAG+%7C+Agentic+LangGraph+Runtime+%7C+ML+Fraud+Ensemble;Row-Level+Security+%7C+Human-in-the-Loop+Sign-off;Evidence-Cited+Findings+%E2%80%94+Never+a+Fabricated+Citation" alt="Typing SVG" />
</div>

<br/>

<div align="center">

**Version:** 1.0.0 &nbsp;·&nbsp; **Status:** v1 — deployable ([runbook](docs/DEPLOYMENT.md) · [changelog](CHANGELOG.md) · [selling guide](docs/SELLING_EVIDLINE.md)) &nbsp;·&nbsp; **Author:** [Ramesh Shrestha](https://github.com/RameshSTA)

[![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20Hexagonal-3b6e4d?style=for-the-badge)](#4-technology-stack)&nbsp;
[![Frontend](https://img.shields.io/badge/Frontend-Next.js%2015%20%2B%20React%2019-1c2a4a?style=for-the-badge)](#4-technology-stack)&nbsp;
[![Agents](https://img.shields.io/badge/Agents-LangGraph%20%2B%20LiteLLM-6b4fa0?style=for-the-badge)](#5-ai-architecture)&nbsp;
[![Data](https://img.shields.io/badge/Data-Postgres%20%2B%20pgvector%20%2B%20Neo4j-2c5f7c?style=for-the-badge)](#12-database-design)&nbsp;
[![Tests](https://img.shields.io/badge/Unit%20Tests-1840%20passing%20(unit%20only)-2f6f3e?style=for-the-badge)](#16-testing)&nbsp;
[![License](https://img.shields.io/badge/License-Proprietary-9b6b1f?style=for-the-badge)](#21-license)

</div>

<br/>

<div align="center">

### 🎬 Live Walkthrough — new design

[![AuditMind AI walkthrough in the new AuditMind design — the problem, upload evidence, hybrid search, risk scan, finding review, human sign-off, and report download](assets/demo-walkthrough.gif)](assets/demo-walkthrough-new-design.mp4)

<sub>72-second walkthrough ([MP4, 619 KB](assets/demo-walkthrough-new-design.mp4); GIF above is the inline preview) in the new AuditMind design — clean white layout, blue #1a73e8, huge centred hero — showing the real flow in plain English: (1) the problem — auditors checking only a sample by hand; (2) upload evidence; (3) hybrid search with citations; (4) run the risk scan on every transaction; (5) review a finding in plain English; (6) confirm it — human sign-off; (7) download the report. **This is a rendered walkthrough of the new UI, not a screen recording of the live stack** — a fresh recording of the live app needs Docker (`make dev`), which was not available when this was made. Sample data only — no real client data.</sub>

<sub>Earlier recording: the 41-second walkthrough ([MP4, 753 KB](assets/demo-walkthrough.mp4)) is a real screen recording of the app against the live local stack with the checked-in sample engagement ("FY2026 Q1 Accounts Payable Audit"), but it shows the earlier dark-blue UI, not the current AuditMind rebuild in `apps/web`.</sub>

</div>

---

<div align="center">

### The Problem

</div>

<div align="justify">

A financial-controls audit generates hundreds of source documents and thousands of ledger
transactions per engagement, and manual workpaper review does not scale with that volume. Most
"AI audit tools" on the market solve this by cutting a corner: either they summarize documents
with no traceable evidence back to source text, or they let an LLM directly assert a finding with
no human gate before it counts. AuditMind AI refuses both shortcuts.

</div>

| Without AuditMind AI | With AuditMind AI |
|---|---|
| Evidence review is manual, page by page, across hundreds of documents | Hybrid keyword + semantic search across every document, cited to an exact source offset |
| Fraud signals hide in thousands of transactions no reviewer can eyeball at scale | A forensic rule engine *and* an ML ensemble score every transaction, cross-validated against its own accuracy |
| "AI audit tools" assert findings with no traceable evidence | Every finding is evidence-cited and requires mandatory human confirm/reject before it counts |
| A chatbot describes what it *would* do | An Ray takes six real backend actions directly, or hands off to a 9-role LangGraph investigation agent |
| Vendor fraud rings hide across differently-formatted vendor names | A Neo4j knowledge graph resolves vendor identity deterministically and exposes the full payment network |

<div align="justify">

**AI can propose, retrieve, and draft — but every artifact that leaves the system as a finding or
report must be explicitly signed off by a person**, and every action the AI takes must be a real,
auditable operation, never a fabricated confirmation. This shows up down to the level of individual
prompts: Ray's own reference material (`ray_reference.py`) is written to describe
*only what the platform can currently do*, specifically so the model can never describe a
designed-but-unbuilt feature as if it already shipped.

> **Scope note.** Everything described in this document reflects what is actually implemented and
> verified in this repository today, down to the exact rule thresholds, model hyperparameters, and
> prompt logic. Where something is designed but not yet built, it is called out explicitly — in
> [Future Enhancements](#19-future-enhancements) or inline as a stated gap — rather than glossed
> over. This document does not describe aspirational features.

</div>

---

<div align="justify">

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Features](#2-features)
3. [System Architecture](#3-system-architecture)
4. [Technology Stack](#4-technology-stack)
5. [AI Architecture](#5-ai-architecture)
6. [Embedding Model](#6-embedding-model)
7. [Vector Database](#7-vector-database)
8. [Retrieval-Augmented Generation (RAG)](#8-retrieval-augmented-generation-rag)
9. [Fraud Detection & the ML Risk Ensemble](#9-fraud-detection--the-ml-risk-ensemble)
10. [Data Pipeline](#10-data-pipeline)
11. [API Documentation](#11-api-documentation)
12. [Database Design](#12-database-design)
13. [Security](#13-security)
14. [Performance](#14-performance)
15. [Deployment](#15-deployment)
16. [Testing](#16-testing)
17. [Architecture Decisions](#17-architecture-decisions)
18. [Challenges & Solutions](#18-challenges--solutions)
19. [Future Enhancements](#19-future-enhancements)
20. [Contributing](#20-contributing)
21. [License](#21-license)
22. [Acknowledgements](#22-acknowledgements)

---

## 1. Project Overview

### What it is

A financial-controls audit generates hundreds of source documents and thousands of ledger
transactions per engagement. AuditMind AI turns that raw pile into a working set an auditor can
actually reason about — evidence is ingested and made searchable two ways (keyword and semantic),
every transaction is scored by a forensic-accounting rule engine *and* an ML ensemble, vendor
identities are resolved into a knowledge graph, and risk findings are drafted with evidence
citations that a human must confirm, edit, or reject before anything reaches a report.

### Why it was built

Manual audit workpaper review does not scale with transaction volume, and most "AI audit tools"
in the market either (a) summarize documents without traceable evidence, or (b) let an LLM
directly assert a finding with no human gate. AuditMind AI is built around a different premise:
**AI can propose, retrieve, and draft — but every artifact that leaves the system as a finding or
report must be explicitly signed off by a person**, and every action the AI takes must be a real,
auditable operation, never a fabricated confirmation. This shows up everywhere in the codebase,
down to the level of individual prompts: Ray's own reference material
(`ray_reference.py`) is written to describe *only what the platform can currently do*,
specifically to stop the model from describing designed-but-unbuilt features as if they existed.

### Target users

Internal audit teams, forensic/fraud investigators, and GRC (governance, risk, compliance)
analysts running a financial-controls engagement — the kind of work firms like the Big Four and
internal audit functions at large enterprises perform. The platform models five engagement roles
explicitly in its authorization layer (`identity/domain/entities.py`, `EngagementRole`):
**Auditor**, **FraudAnalyst**, **ComplianceManager**, **CAE**, and **Admin** — every role-gated endpoint documented in
this README states exactly which of these can call it.

### Key capabilities

| Capability | Summary |
|---|---|
| Evidence ingestion | Upload, dedupe (content hash), parse, and paragraph-aware chunk documents |
| Hybrid retrieval | Postgres full-text search + pgvector semantic search (two independent legs) |
| Forensic rule engine | Benford's Law leading-digit test, duplicate-payment detection, threshold/round-dollar structuring — real forensic-accounting heuristics, not placeholder checks |
| ML fraud ensemble | Isolation Forest + HDBSCAN cohort clustering + vendor-tenure graph centrality, combined by a fixed weighted-linear formula |
| Model validation | A dedicated endpoint that cross-validates the ML signals (5-fold stratified k-fold, bootstrap cluster-stability, ablation of the combiner's own weights) — the platform measures its own model's separative power, not just its output |
| Knowledge graph | Neo4j vendor entity resolution via Unicode-normalized exact matching across documents and transactions |
| Findings & reporting | Evidence-cited findings, mandatory human confirm/reject, Markdown + PDF export |
| Ray | One router LLM call per message → grounded direct answer, a real backend action, or a hand-off to the investigation agent |
| Investigation agent | A 9-role, 11-node LangGraph state machine with an input guardrail, an LLM-as-judge groundedness evaluator, an output guardrail, and a human-in-the-loop interrupt |
| Audit trail | Append-only log with no `UPDATE`/`DELETE` grant at the database level |
| Observability | OpenTelemetry traces/metrics, Prometheus, Grafana, out of the box in local dev |

### Business and technical value

- **Business value:** shrinks the time between "evidence lands in the engagement" and "a
  defensible, evidence-linked finding exists," while keeping a human in the loop on every
  disposition — auditability of the AI's own actions is a first-class design goal, not an
  afterthought. The platform is also honest about the limits of its own ML signals: the
  model-validation endpoint and its ablation study exist specifically so a firm adopting this
  platform doesn't have to take the fraud-scoring ensemble's competence on faith.
- **Technical value:** demonstrates a production-shaped agentic AI system — bounded contexts, Row-
  Level Security enforced by the database rather than application code, a real (not mocked) RAG
  pipeline, an actual ML ensemble with documented hyperparameters and a self-validation endpoint
  (not a rules-only "fraud detector" wearing an ML label), and an agent runtime that is a genuine
  state machine with explicit tool-call boundaries and two separate guardrail checkpoints, not a
  single unconstrained LLM loop.

---

## 2. Features

### Core Features

- Document upload with SHA-256 content-hash deduplication, parsing, and paragraph-aware chunking
- Transaction import and a three-rule forensic-accounting anomaly scanner (see [Section 9](#9-fraud-detection--the-ml-risk-ensemble))
- Evidence-cited finding drafting with mandatory confirm/reject/edit human sign-off
- Markdown and PDF report generation from confirmed findings only
- Append-only audit trail (no `UPDATE`/`DELETE` grant at the database level)
- Investigation case workspace (gather evidence → draft → human sign-off)

### AI Features

- Hybrid retrieval: Postgres full-text search (keyword) and pgvector similarity search (semantic), fused by reciprocal rank fusion into one default search (`GET /search/hybrid`); the two legs remain callable separately
- ML fraud-scoring ensemble: Isolation Forest (`contamination="auto"`) + HDBSCAN (`min_cluster_size=5`) cohort clustering + vendor-tenure graph centrality, combined by fixed weights (`0.40 / 0.30 / 0.15 / 0.15`)
- A dedicated model-validation endpoint: 5-fold stratified cross-validation, bootstrap cluster-stability analysis, and a per-signal ablation study
- Neo4j knowledge graph for vendor entity resolution via Unicode (NFKC) normalization + case-folding — no fuzzy matching, a deterministic canonical key per vendor
- Ray: one router LLM call per chat message → direct answer, one of six real backend actions, or a hand-off to the investigation agent
- A 9-role, 11-node LangGraph investigation runtime: input guardrail → planner → a dispatched subset of four evidence specialists → context engineering → LLM-as-judge evaluator → output guardrail → human-in-the-loop interrupt → report generation
- Least-privilege tool registry: every agent role is mapped to the exact tools it may call, denying anything not explicitly listed

### User Features

- Self-service sign-up/sign-in with role selection and just-in-time engagement provisioning
- Keyboard-first command palette (<kbd>⌘</kbd>/<kbd>Ctrl</kbd>+<kbd>K</kbd>) sharing one navigation source of truth with the sidebar
- Risk, Fraud Detection, Knowledge Graph, Findings, Reports, Investigations, Monitoring, Evaluation, and Ray workspaces
- Toast confirmations for non-destructive actions, modal confirmations for mutations that need one

### Security Features

- Row-Level Security on every engagement-scoped Postgres table, enforced by the database, not application code
- Dedicated least-privilege `auditmind_app` database role — the application never connects as a superuser
- OIDC (Entra ID) authentication with RS256 JWT validation against a JWKS endpoint
- Two-layer authorization: coarse role check from the JWT, fine-grained engagement membership re-checked against the database on every request (JWT claims are never trusted for membership)
- Server-side BFF: bearer tokens never reach the browser

### Performance Features

- Async I/O throughout the backend (FastAPI + SQLAlchemy 2.0 async + asyncpg)
- Embedding inference offloaded to a thread pool so it never blocks the event loop
- Idempotent embedding and risk-scoring endpoints (`ON CONFLICT DO NOTHING` upserts) safe to re-run
- Query-time HNSW recall/latency tuning (`ef_search`) on vector similarity search
- Cached JWKS signing keys (60-minute TTL) instead of a network round-trip per request

### Developer Features

- Hexagonal layering (`domain → application → infrastructure → interface`) enforced one-directionally by `import-linter` in CI, not just convention
- `ruff` linting, `mypy --strict` type-checking, and pre-commit hooks across both Python services
- Two independent CI pipelines (`apps/api`, `services/agent-orchestrator`), each running lint → type-check → unit tests → integration tests → Docker build
- One-command local dev bootstrap (`make dev`) and a bundled sample dataset (`make seed-sample`) for demoing without real client data

---

## 3. System Architecture

This section describes **what this repository actually runs**. It is a local Docker Compose
stack with two application processes, two databases, a filesystem blob volume, and an
OpenTelemetry sidecar. Azure IaC (`infra/azure/main.bicep`, Container Apps) and a CD workflow exist for deployment; there is no Kubernetes or cloud vector store in-tree.

The visual centre of the design is the **LangGraph investigation runtime**, sitting beside a
**real RAG pipeline** (Postgres full-text + pgvector) and **fraud intelligence** (rule engine +
ML ensemble in `apps/api`, not inside the LLM). A **human** must sign off before a finding or
an investigation report counts.

### How to read the layers

| Layer | What it is in this repo | What it is not |
|---|---|---|
| **User / presentation** | Next.js 15 App Router workspace. The browser only calls same-origin BFF routes; a session cookie stays on the server. | A SPA that holds a JWT and calls FastAPI from the browser |
| **API / application** | `apps/api` — one FastAPI modular monolith with eight bounded contexts and hexagonal layers | A microservice per context |
| **AI / agent intelligence** | `services/agent-orchestrator` — Ray (one router LLM call) **or** an 11-node LangGraph investigation | One unconstrained chat loop that “does everything” |
| **Data** | PostgreSQL 16 + pgvector **and** Neo4j 5 as two different stores; local blob volume for files | Pinecone / Weaviate / a graph packed into Postgres |
| **External services** | LiteLLM gateway (`primary-model` → `openai/gpt-4o`); Entra JWKS when configured | A hard-coded Anthropic SDK in the running config |
| **Security / governance** | RS256 JWT, DB membership re-check, Postgres RLS, append-only audit log, HITL + finding confirm, per-user/per-engagement/per-IP rate limiting (429 + `Retry-After`) | RLS on Neo4j; a secrets manager |
| **Observability** | structlog JSON + OTLP → Collector → Prometheus → Grafana | Apps scraping Prometheus themselves |
| **CI/CD** | Two GitHub Actions pipelines: lint, import-linter, mypy, tests, Docker **build as a check** | Image push, deploy, or cloud IaC |

### Main system architecture

The twelve boxes below are the runtime map. LangGraph internals stay in the investigation
subgraph so this picture stays readable.

```mermaid
flowchart LR
    subgraph Presentation["User / presentation"]
        AUD["Auditors"]
        WEB["Next.js workspace + BFF<br/>apps/web"]
    end

    subgraph SecurityGov["Security / governance"]
        ENTRA["Entra ID OIDC / JWKS<br/>or local register + dev-auth"]
        HITL["Human sign-off<br/>HITL interrupt + finding confirm"]
    end

    subgraph APILayer["API / application"]
        CORE["FastAPI modular monolith<br/>apps/api :8000"]
    end

    subgraph AILayer["AI / agent intelligence"]
        AGENT["Ray router + LangGraph<br/>agent-orchestrator :8001"]
        LLM["LiteLLM gateway<br/>primary-model → gpt-4o"]
    end

    subgraph DataLayer["Data layer"]
        PG[("PostgreSQL 16 + pgvector<br/>RLS + FTS + vectors")]
        NEO[("Neo4j 5<br/>vendor graph")]
        BLOB["Local blob volume<br/>evidence + PDFs"]
    end

    subgraph Observe["Observability"]
        OTEL["OTel Collector"]
        PROM["Prometheus"]
        GRAF["Grafana"]
    end

    subgraph CICD["CI"]
        GHA["GitHub Actions<br/>lint · mypy · tests · image"]
    end

    AUD -->|"session cookie"| WEB
    WEB -->|"BFF bearer /v1"| CORE
    WEB -->|"BFF ray / runs"| AGENT
    ENTRA -->|"verify RS256 JWT"| CORE
    ENTRA -->|"verify RS256 JWT"| AGENT
    AGENT -->|"tools: search, scan, graph, draft"| CORE
    AGENT -->|"complete()"| LLM
    CORE -->|"SQL + SET app.current_user_id"| PG
    AGENT -->|"agent.messages RLS"| PG
    CORE -->|"Cypher MERGE / traverse"| NEO
    CORE --> BLOB
    WEB -->|"resolve HITL / confirm finding"| HITL
    HITL --> AGENT
    HITL --> CORE
    CORE -.->|"OTLP"| OTEL
    AGENT -.->|"OTLP"| OTEL
    OTEL --> PROM --> GRAF
```

**How a request actually moves.** The auditor never talks to Postgres, Neo4j, or LiteLLM
directly. The UI talks to the BFF; the BFF attaches a bearer token; FastAPI or the agent
service validates that token, re-checks engagement membership in the database, then either
runs a use case or (for Ray) spends one LLM call deciding what to do.

### Primary audit-investigation flow

This is the path the product is built around:

1. **Auditor works in a panel** (documents, risk, knowledge graph, findings, investigations, Ray).
2. **BFF** (`apps/web/src/app/api/bff/`) uses the session cookie, mints/attaches a bearer token
   **on the server**, and proxies to `apps/api` (`:8000`) or `agent-orchestrator` (`:8001`).
3. **Authentication.** `shared/auth.py` verifies RS256 against a JWKS URI (`AUDITMIND_ENTRA_*` /
   `AGENT_ENTRA_*`). Locally, if Entra env is unset, identity also supports email/password
   register/login, and `apps/web` can publish a **dev-auth JWKS** (`docker-compose.dev-auth.yml`)
   so the same JWT path works without a real tenant.
4. **Authorization.** JWT `roles` are a coarse gate. Engagement access is **re-read from
   `identity.engagement_members`**, not trusted from the token. The session then
   `SET app.current_user_id` so **Row-Level Security** filters every engagement-scoped table.
5. **Ray** (`POST /v1/engagements/{id}/ray/messages`) makes **one** router LLM call and
   must return JSON: `"answer"` | `"action"` | `"investigate"`. Invalid JSON falls back to
   `"answer"`. Direct answers are grounded in `ray_reference.py` (what the platform can do
   *today*). Actions are six real HTTP calls into `apps/api`, allowed only for the
   `ray_actions` tool-registry role. Investigate hands off to LangGraph.
6. **LangGraph** gathers evidence through least-privilege tools (hybrid search, graph traverse,
   anomaly/risk reads, finding drafts). Specialists do not call `run_risk_scan` themselves —
   they explain scores the API already computed.
7. **Human gate.** The graph **interrupts** at `hitl` (approve / reject / edit). Independently,
   draft findings in `apps/api` stay drafts until an Auditor or Fraud Analyst **confirm** or
   **reject**. Reports are generated from **confirmed** findings only.
8. **Audit trail** is append-only: no `UPDATE`/`DELETE` grant on the events table. The agent
   never silently publishes an official finding.

```mermaid
sequenceDiagram
    actor Auditor
    participant UI as RayPanel
    participant Orc as agent-orchestrator
    participant Router as RayChatService
    participant API as apps/api
    participant Graph as LangGraph runtime

    Auditor->>UI: Sends a chat message
    UI->>Orc: POST /v1/engagements/{id}/ray/messages
    Orc->>Router: send_message()
    Router->>Router: One LLM call → JSON: answer / action / investigate
    alt Direct answer
        Router-->>UI: Grounded in ray_reference.py
    else One of six real actions
        Router->>API: HTTP call (scan, score, resolve vendors, ...)
        API-->>Router: Real result
        Router-->>UI: Description of what actually ran
    else Multi-step investigation
        Router->>Graph: Hand off to the investigation graph
        Note over Graph: guardrail_in → planner → specialists → context_engineering → evaluation → guardrail_out
        Graph->>Graph: HITL interrupt — process may pause here
        Auditor->>Graph: Resolve checkpoint (approve / reject / edit)
        Graph-->>UI: report_generation output, evidence-cited
    end
```

### LangGraph + RAG + fraud (the intelligence core)

**Nine investigation roles** (`planner`, `retrieval`, `sql`, `knowledge_graph`,
`fraud_detection`, `context_engineering`, `evaluation`, `guardrail`, `report_generation`)
compile to **eleven nodes**: `guardrail` runs twice (in and out), and `hitl` is a checkpoint,
not a role. A tenth enum value, `ray_actions`, exists only for Ray’s mutating tools
and is not a graph node.

```mermaid
flowchart TD
    START([START]) --> GIN[guardrail_in]
    GIN -->|halt: prompt-injection| END1([END])
    GIN -->|proceed| PLANNER[planner]
    PLANNER -->|subset the plan needs| RETRIEVAL[retrieval]
    PLANNER --> SQL[sql]
    PLANNER --> KG[knowledge_graph]
    PLANNER --> FRAUD[fraud_detection]
    RETRIEVAL --> CTX[context_engineering]
    SQL --> CTX
    KG --> CTX
    FRAUD --> CTX
    CTX --> EVAL[evaluation]
    EVAL -->|proceed| GOUT[guardrail_out]
    EVAL -->|replan, cap AGENT_MAX_REPLANS| PLANNER
    EVAL -->|cannot_conclude| END2([END])
    GOUT -->|halt| END3([END])
    GOUT -->|await_review| HITL{{hitl interrupt}}
    HITL -->|report| REPORT[report_generation]
    HITL -->|end| END4([END])
    REPORT --> END5([END])
```

**RAG (two legs, fused by default).** Upload → SHA-256 dedupe → parse → paragraph chunking into
`ingestion.chunks` (generated `tsvector`) → an embedding step writes
`retrieval.chunk_embeddings` (`vector(1024)`, BGE-M3 in-process, L2-normalized), synchronously
(`POST .../embeddings`) or as an async job (`POST .../embeddings/jobs` → 202, pollable, with a
per-document job history). Query time defaults to the fused search `GET /search/hybrid`
(reciprocal rank fusion, k=60) — the Evidence panel, the BFF search route, and the investigation
agent's retrieval tool all use it; `GET /search` (keyword) and `GET /search/semantic` (pgvector
`<=>`) remain available as single legs. Citations use chunk character offsets.

**Fraud intelligence lives in `apps/api` risk, not in the LLM.** Three forensic rules
(Benford MAD, duplicate payments, threshold / round-dollar) plus an ML ensemble (Isolation
Forest + HDBSCAN + vendor-tenure centrality, linear weights `0.40 / 0.30 / 0.15 / 0.15`).
The `fraud_detection` node **triages pre-computed signals**; its prompt forbids computing a
score itself.

**Honest gap on `sql`:** the node and `run_sql_template` tool exist; no `apps/api` endpoint
currently executes a parameterized SQL template. It is a wired specialist with no live backend.

### Postgres + pgvector vs Neo4j

Keep these as **two stores with two isolation stories**:

| Store | Holds | Isolation |
|---|---|---|
| **PostgreSQL 16 + pgvector** | Identity, documents, chunks, embeddings, transactions, anomalies, findings, reports, investigations, audit events, Ray `agent.messages` | **RLS** on 27 tables in `apps/api` with `FORCE` (25 engagement-scoped + `identity.engagement_members` self-only + `risk.model_versions` global-by-role, same precedent as the agent's `agent.prompt_versions`); `identity.users` / `tenants` / `engagements` have no RLS — see §12; app connects as least-privilege `auditmind_app` |
| **Neo4j 5** | Canonical vendor nodes and payment links (`MERGE`, NFKC + casefold exact match — not fuzzy) | **Application filters** (Neo4j has no RLS). Cross-engagement leakage is a code concern, tested in integration tests |
| **Local blob volume** | Original uploads and lazily rendered PDFs | Filesystem path under `AUDITMIND_BLOB_STORAGE_ROOT`; coded as a stand-in for Azure Blob |

Agent Orchestration shares the **same Postgres instance** under its own `agent` schema and
Alembic history. The two Python packages never import each other; the agent talks to `apps/api`
over HTTP for tools.

### Human approval / sign-off

Two gates, same governance idea (`approve` / `reject` / `edit`):

- **Finding sign-off** in `reporting`: draft → confirm or reject (Auditor / Fraud Analyst).
- **Investigation HITL** in LangGraph: `interrupt()` plus `interrupt_before=["hitl"]`. The
  checkpointer is **durable Postgres** (`AsyncPostgresSaver`, `agent_checkpoints` schema,
  `services/agent-orchestrator/src/agent_orchestrator/infrastructure/checkpointer.py`,
  migration `d3a70004de04`): a run paused for review survives a process restart. In-memory
  (`InMemorySaver`) is only a loud fallback if Postgres is unreachable at startup.

The UI’s live HITL path is Ray `.../ray/messages/{id}/resolve`, not a separate
standalone agent-runs BFF (those unused proxy routes were removed).

### High-level service map (bounded contexts)

```mermaid
flowchart LR
    subgraph Client
        UI["Next.js Auditor Workspace<br/>(App Router + BFF)"]
    end

    subgraph Backend["apps/api — FastAPI modular monolith"]
        Identity["identity"]
        Ingestion["ingestion"]
        Retrieval["retrieval<br/>(keyword + vector)"]
        Risk["risk<br/>(rule engine + ML ensemble)"]
        KG["knowledge graph"]
        Reporting["reporting<br/>(findings + PDF)"]
        Audit["audit_trail<br/>(append-only)"]
        Investigations["investigations"]
    end

    subgraph Agents["services/agent-orchestrator"]
        Ray["Ray chat<br/>(router LLM call)"]
        Graph["LangGraph<br/>9 investigation roles, 11 nodes"]
        Tools["Least-privilege tool registry"]
    end

    subgraph Data
        PG[("PostgreSQL 16 + pgvector")]
        Neo[("Neo4j 5")]
        Blob[("Local blob volume")]
    end

    subgraph Observability
        Otel["OpenTelemetry Collector"]
        Prom["Prometheus"]
        Graf["Grafana"]
    end

    UI -->|bearer token, server-side| Backend
    UI -->|ray chat| Ray
    Ray -->|direct action, real HTTP| Backend
    Ray -->|multi-step handoff| Graph
    Graph --> Tools --> Backend
    Backend --> PG
    KG --> Neo
    Ingestion --> Blob
    Reporting --> Blob
    Backend -.-> Otel --> Prom --> Graf
```

### Hexagonal layering inside `apps/api`

Every bounded context follows the same one-way layering:

```mermaid
flowchart TB
    subgraph Context["One bounded context, e.g. reporting/"]
        direction TB
        Interface["interface/<br/>router.py, schemas.py, dependencies.py<br/>(HTTP boundary, Pydantic validation)"]
        Application["application/<br/>services.py<br/>(use cases, orchestration)"]
        Domain["domain/<br/>entities.py, ports.py<br/>(business rules, no framework deps)"]
        Infrastructure["infrastructure/<br/>models.py, repository.py<br/>(SQLAlchemy, Neo4j, filesystem)"]
    end
    Interface --> Application
    Application --> Domain
    Application --> Infrastructure
    Infrastructure -.implements.-> Domain
```

`import-linter` enforces this in CI: `domain` cannot import `infrastructure` or `interface`;
one context cannot reach into another context's internals. The audit-trail recorder is the one
deliberate shared exception, and it is safe because it lives in `shared/` (the cross-cutting
kernel, like `shared/orm_base.py`) and writes with raw SQL against the table-path string — it
imports nothing from any bounded context, so no context depends on another context's internals.
`reporting`, `risk` and `investigations` each keep a thin re-export in their own
`infrastructure/audit_recorder.py` so their existing import paths do not change.

### Request lifecycle (BFF + JWT + RLS)

```mermaid
sequenceDiagram
    actor Auditor
    participant Web as Next.js UI
    participant BFF as Next.js BFF
    participant API as apps/api
    participant PG as PostgreSQL RLS

    Auditor->>Web: e.g. confirm finding
    Web->>BFF: fetch (same-origin, session cookie)
    BFF->>BFF: Attach bearer token (server-side only)
    BFF->>API: HTTP + Authorization header
    API->>API: Validate JWT RS256 via JWKS
    API->>API: require_engagement_member — DB re-check
    API->>PG: SET app.current_user_id, then query
    PG-->>API: RLS-filtered rows only
    API-->>BFF: JSON
    BFF-->>Web: JSON
    Web-->>Auditor: Updated UI
```

### Backend, frontend, and data (in one place)

- **Backend.** FastAPI + SQLAlchemy 2.0 async + Alembic. Contexts under
  `apps/api/src/auditmind_api/`: `identity`, `ingestion`, `retrieval`, `risk`, `kg`,
  `reporting`, `audit_trail`, `investigations`, `etl` (Phase 7 Spark SQL medallion
  pipelines), plus `shared/` (settings, auth, logging,
  telemetry, Neo4j driver, ORM base, roles). HTTP routes: [Section 11](#11-api-documentation).
- **Frontend.** Next.js 15, TanStack Query, Tailwind. BFF under `apps/web/src/app/api/bff/`
  proxies to both backends. Frontend tests: Vitest, 100 tests (`tests/` — nav,
  workspace, catalog, query/notebook, charts, governance, component, virtualization,
  ETL-helper and knowledge-graph layout tests); `tsc --noEmit`, `next lint` and
  `next build` all clean.
- **Agent service.** Routes are still declared in `main.py` (not split per-context the way
  `apps/api` is). Ray messages are RLS-scoped to `user_id` so teammates do not see each
  other's chats.

### Deployment architecture (what `make dev` starts)

```mermaid
flowchart TB
    subgraph Compose["docker-compose.yml — local and CI shape, not a cloud target"]
        PG[(postgres:pgvector-pg16 :5433)]
        Neo[(neo4j:5-community :7474 / :7687)]
        Migrate["migrate — alembic upgrade"]
        AgentMigrate["agent-migrate — alembic upgrade"]
        API["api :8000"]
        Agent["agent-orchestrator :8001"]
        OtelC["otel-collector :4317/:4318"]
        Prom["prometheus :9090"]
        Graf["grafana :3001"]
    end
    Migrate --> API
    AgentMigrate --> Agent
    Migrate -.->|identity FKs first| AgentMigrate
    API --> PG
    Agent --> PG
    API -.-> Neo
    API -.-> OtelC --> Prom --> Graf
```

Compose comments in this repo state it is **local development and CI**, not a production
deployment target. Azure deployment lives separately in `infra/azure/main.bicep` (Container Apps,
ACR, Key Vault, PostgreSQL Flexible Server, Redis) and `.github/workflows/cd.yml`, which builds, pushes
to ACR and deploys; the `build-image` CI job itself only builds as a correctness check.

### Security architecture (summary)

Full detail: [Section 13](#13-security).

- **OIDC / Entra ID** when JWKS/issuer/audience env vars are set. Cached JWKS (60 minutes) with
  one refresh on unknown `kid`.
- **Two-layer authZ:** JWT roles + database membership. Tokens cannot grant an engagement the
  DB does not currently list.
- **RLS** with `FORCE ROW LEVEL SECURITY` on identity-sensitive tables; `engagement_id`
  denormalized onto child rows so policies stay single-hop.
- **BFF** so XSS in the UI cannot steal a bearer token from `localStorage`.
- **Dev-only bypass:** if Entra env is empty, JWT validation has nothing to check against —
  local-only posture, not a feature flag. `dev-auth.ts` ships a throwaway RS256 keypair for
  Compose and must not be enabled outside local dev.

### Observability

`shared/logging.py` emits one JSON object per line (`structlog`) with `trace_id` /
`engagement_id` / `run_id` bound via context vars. Counters include
`auditmind.documents_ingested_total`, `auditmind.findings_created_total`,
`auditmind.anomalies_detected_total`, `auditmind.risk_scores_computed_total`. FastAPI,
SQLAlchemy, and outbound `httpx` are auto-instrumented. Export is OTLP gRPC to the Collector;
the Collector remote-writes metrics to Prometheus. Grafana is pre-provisioned.

### CI/CD

| Pipeline | What it runs |
|---|---|
| `.github/workflows/ci.yml` | `apps/api`: ruff, import-linter, mypy `--strict`, unit tests, integration tests (live `pgvector` + Neo4j), Docker build |
| `.github/workflows/ci-agent-orchestrator.yml` | Same shape for `services/agent-orchestrator` |
| `.pre-commit-config.yaml` | Local ruff / hooks |

There is no CD job. Production deploy is [Future Enhancements](#19-future-enhancements).

### Honest gaps (do not read the diagrams as if these already shipped)

| Topic | Reality in this repository |
|---|---|
| LLM default | Checked-in LiteLLM routes `primary-model` to **OpenAI GPT-4o**, not `claude-primary` |
| `sql` specialist | Graph node + tool registry entry; **no live SQL-template API** |
| Hybrid search | Fused by reciprocal rank fusion (`GET /search/hybrid`, k=60) and the default in the UI, the BFF, and the agent's retrieval tool; single legs still callable separately |
| Agent checkpoints | **Durable Postgres** (`AsyncPostgresSaver`, `agent_checkpoints` schema); falls back to in-memory with a loud warning only if Postgres is unreachable at startup |
| Neo4j tenancy | Application-enforced, not RLS |
| Production | Azure Container Apps via `infra/azure/main.bicep` + `cd.yml` (not yet exercised against a live subscription from this repo); Compose for local/CI |
| Secrets / rate limits | Pluggable secret store (env vars locally, Azure Key Vault in cloud); Redis-backed rate limiter (429 + `Retry-After`) |
| Frontend tests | Vitest unit tests only — 100 tests (nav, workspace, catalog, query/notebook, charts, governance, component, virtualization, ETL-helper, knowledge-graph layout, AI-tools, Wave 3 panels); no end-to-end browser tests |
| Embedding jobs | Sync by default from the UI — the Evidence panel's "Generate embeddings" button calls the sync endpoint (`POST .../embeddings` → 201); async jobs (`POST .../embeddings/jobs` → 202 + poll, per-document history) are available and are what the seed script uses |

Further design notes: RAG [§8](#8-retrieval-augmented-generation-rag), fraud [§9](#9-fraud-detection--the-ml-risk-ensemble),
schema [§12](#12-database-design), ADRs [§17](#17-architecture-decisions).

### Component Architecture

`apps/api` is one FastAPI deployable containing eight bounded contexts. Every context follows the
same internal layering:

```mermaid
flowchart TB
    subgraph Context["One bounded context, e.g. reporting/"]
        direction TB
        Interface["interface/<br/>router.py, schemas.py, dependencies.py<br/>(HTTP boundary, Pydantic validation)"]
        Application["application/<br/>services.py<br/>(use cases, orchestration)"]
        Domain["domain/<br/>entities.py, ports.py<br/>(business rules, no framework deps)"]
        Infrastructure["infrastructure/<br/>models.py, repository.py<br/>(SQLAlchemy, Neo4j, filesystem)"]
    end
    Interface --> Application
    Application --> Domain
    Application --> Infrastructure
    Infrastructure -.implements.-> Domain
```

`import-linter` enforces this one-directionally in CI: `domain` cannot import `infrastructure` or
`interface`; one context cannot reach into another context's internals. The audit-trail recorder
is the one deliberate shared exception, and it is safe because it lives in `shared/` (the
cross-cutting kernel) and writes with raw SQL — it imports nothing from any bounded context, so
no context depends on another context's internals. `reporting`, `risk` and `investigations` each
keep a thin re-export in their own `infrastructure/audit_recorder.py`; the earlier three
separate copies (which differed only in their docstrings) were deduplicated into that one
shared implementation in Phase 0.

### Request Lifecycle

```mermaid
sequenceDiagram
    actor Auditor
    participant Web as Next.js UI
    participant BFF as Next.js BFF (route handler)
    participant API as apps/api (FastAPI)
    participant PG as PostgreSQL (RLS)

    Auditor->>Web: Interacts with a panel (e.g. confirm finding)
    Web->>BFF: fetch (same-origin, session cookie)
    BFF->>BFF: Attach caller's bearer token (server-side only)
    BFF->>API: HTTP request with Authorization header
    API->>API: Validate JWT (RS256, JWKS) — shared/auth.py
    API->>API: require_engagement_member() — re-check membership in DB
    API->>PG: SET app.current_user_id, then run query
    PG-->>API: RLS-filtered rows only
    API-->>BFF: JSON response
    BFF-->>Web: JSON response
    Web-->>Auditor: Updated UI
```

### Ray / Investigation Flow

```mermaid
sequenceDiagram
    actor Auditor
    participant UI as RayPanel
    participant Orc as agent-orchestrator
    participant Router as RayChatService (router LLM call)
    participant API as apps/api (real HTTP)
    participant Graph as LangGraph runtime

    Auditor->>UI: Sends a chat message
    UI->>Orc: POST /v1/engagements/{id}/ray/messages
    Orc->>Router: send_message()
    Router->>Router: One LLM call → JSON: "answer" | "action" | "investigate"
    alt Direct answer
        Router-->>UI: Grounded answer (ray_reference.py facts only)
    else One of six real actions
        Router->>API: HTTP call (e.g. run_risk_scan, resolve_vendors)
        API-->>Router: Real result
        Router-->>UI: Accurate description of what happened
    else Multi-step investigation
        Router->>Graph: Hand off to the investigation graph
        Note over Graph: guardrail_in -> planner -> dispatched specialists -><br/>context_engineering -> evaluation -> guardrail_out
        Graph->>Graph: Human-in-the-loop interrupt (await_review)
        Note over Graph: Run pauses here until a human resolves it
        Auditor->>Graph: Resolve checkpoint (approve/reject/edit)
        Graph-->>UI: report_generation output, evidence-cited
    end
```

### The Investigation Graph, in Full

The 9 `AgentRole` values (`planner`, `retrieval`, `sql`, `knowledge_graph`, `fraud_detection`,
`report_generation`, `context_engineering`, `evaluation`, `guardrail`) are compiled into an
11-node LangGraph `StateGraph` — `guardrail` runs twice (once as an input filter, once as an
output filter) and the human-in-the-loop interrupt is a graph checkpoint, not a distinct agent
role:

```mermaid
flowchart TD
    START([START]) --> GIN[guardrail_in]
    GIN -->|halt: prompt-injection detected| END1([END])
    GIN -->|proceed| PLANNER[planner]
    PLANNER -->|dispatches the subset the plan calls for| RETRIEVAL[retrieval]
    PLANNER --> SQL[sql]
    PLANNER --> KG[knowledge_graph]
    PLANNER --> FRAUD[fraud_detection]
    RETRIEVAL --> CTX[context_engineering]
    SQL --> CTX
    KG --> CTX
    FRAUD --> CTX
    CTX --> EVAL[evaluation]
    EVAL -->|proceed| GOUT[guardrail_out]
    EVAL -->|replan, bounded by AGENT_MAX_REPLANS| PLANNER
    EVAL -->|cannot_conclude| END2([END])
    GOUT -->|halt| END3([END])
    GOUT -->|await_review| HITL{{hitl interrupt}}
    HITL -->|report| REPORT[report_generation]
    HITL -->|end| END4([END])
    REPORT --> END5([END])
```

**Honest gap:** the `sql` node's system prompt instructs it to "select a parameterized query
template and bind its parameters, never author raw SQL" — but no backing endpoint in `apps/api`
currently executes such a template. It is a wired graph node with no live tool behind it yet.

### Backend Architecture

FastAPI + SQLAlchemy 2.0 (async) + Alembic, organized as eight bounded contexts under
`apps/api/src/auditmind_api/`: `identity`, `ingestion`, `retrieval`, `risk`, `kg` (knowledge
graph), `reporting`, `audit_trail`, `investigations`, plus a `shared/` kernel (settings, auth,
logging, metrics, Neo4j client, ORM base, roles).

### Frontend Architecture

Next.js 15 App Router. Route handlers under `apps/web/src/app/api/bff/` form a Backend-for-Frontend
layer — the browser only ever talks to same-origin BFF routes; the BFF holds the bearer token and
proxies to `apps/api` and `services/agent-orchestrator`. Data fetching uses TanStack Query;
styling uses Tailwind CSS with a small custom design-token layer.

### Database Architecture

A single PostgreSQL 16 instance (with the `pgvector` extension) hosts every bounded context's
tables, each in its own schema (`identity.*`, `ingestion.*`, `retrieval.*`, `reporting.*`, etc.).
Every engagement-scoped table carries `engagement_id` and a Row-Level Security policy — isolation
is a database guarantee. Neo4j hosts the vendor knowledge graph separately (no RLS available
there; isolation is enforced in application code).

### Deployment Architecture

```mermaid
flowchart TB
    subgraph Compose["docker-compose.yml (local dev today; single-host shape)"]
        PG[(postgres:pgvector-pg16<br/>:5433)]
        Neo[(neo4j:5-community<br/>:7474 / :7687)]
        Migrate["migrate<br/>(one-shot alembic upgrade)"]
        AgentMigrate["agent-migrate<br/>(one-shot alembic upgrade)"]
        API["api<br/>:8000"]
        Agent["agent-orchestrator<br/>:8001"]
        OtelC["otel-collector<br/>:4317/:4318"]
        Prom["prometheus<br/>:9090"]
        Graf["grafana<br/>:3001"]
    end
    Migrate --> API
    AgentMigrate --> Agent
    Migrate -.FK dependency.-> AgentMigrate
    API --> PG
    Agent --> PG
    API -.-> Neo
    API -.OTLP.-> OtelC --> Prom --> Graf
```

Azure infrastructure-as-code exists (`infra/azure/main.bicep`; see `infra/azure/README.md`), with
`.github/workflows/cd.yml` building, pushing to ACR and deploying. No Terraform or Kubernetes
manifests exist. Local development remains Docker Compose on a single host.

### Security Architecture

Covered in full in [Section 13 — Security](#13-security).

### Monitoring Architecture

`shared/logging.py` configures `structlog` to emit one JSON object per line to stdout, with
`trace_id`/`engagement_id`/`run_id` bound via context variables. `shared/metrics.py` defines four
OpenTelemetry counters (`auditmind.documents_ingested_total`,
`auditmind.findings_created_total`, `auditmind.anomalies_detected_total`,
`auditmind.risk_scores_computed_total`), incremented from the composition root. Auto-instrumentation
covers FastAPI, SQLAlchemy, and outbound `httpx` calls. Everything is exported via OTLP gRPC to an
OpenTelemetry Collector, which remote-writes metrics into Prometheus; Grafana ships with a
pre-provisioned datasource and dashboard.

---

## 4. Technology Stack

| Technology | Purpose | Why Selected | Benefits |
|---|---|---|---|
| **FastAPI** 0.115 | Backend web framework (both `apps/api` and `services/agent-orchestrator`) | Async-native, Pydantic-integrated request validation, automatic OpenAPI generation | Low-boilerplate typed endpoints; dependency-injection system maps cleanly onto RBAC/RLS checks |
| **SQLAlchemy** 2.0 (async) + **asyncpg** | ORM / database access | Mature migration story via Alembic; async engine avoids blocking the event loop on I/O | Typed models, connection pooling, one query style across all bounded contexts |
| **Alembic** | Schema migrations | Standard SQLAlchemy migration tool; each service keeps its own independent migration history | Reproducible schema evolution, RLS policies and grants versioned alongside tables |
| **PostgreSQL** 16 + **pgvector** | Relational data + vector similarity search | One database serves transactional data, Row-Level Security, full-text search, *and* vector search — no separate vector store to operate | Native RLS for tenant isolation; `pgvector`'s HNSW index gives approximate nearest-neighbor search without a second system |
| **Neo4j** 5 (Community) | Knowledge graph (vendor entity resolution) | Native graph traversal and relationship queries are a poor fit for a relational schema | Fast multi-hop vendor/transaction network queries; Cypher is purpose-built for this |
| **LangGraph** 0.6 | Multi-step investigation agent runtime | Gives an explicit state machine (nodes, edges, interrupts) over agent steps instead of an unconstrained loop | Deterministic control flow, resumable checkpoints, a real human-in-the-loop interrupt primitive |
| **LiteLLM** 1.77 | LLM provider gateway | One client interface across model providers (Anthropic, OpenAI, etc.) via config, not code changes | Swapping models is a config edit, not a redeploy |
| **scikit-learn**, **HDBSCAN**, **sentence-transformers** (BAAI/bge-m3) | ML fraud ensemble + embeddings | Mature, well-understood algorithms; no managed ML service dependency; BGE-M3 is a strong open-weight multilingual embedding model | Runs entirely in-process, CPU-only, no external ML API cost or latency |
| **fpdf2** | PDF report generation | Pure Python — no headless-browser (Chromium/Pango/Cairo) dependency in the container | Small image size, fast, deterministic rendering |
| **Next.js** 15 (App Router) + **React** 19 | Frontend framework | Route handlers double as a server-side BFF; React Server/Client Component split fits the auth model | Bearer tokens never reach the browser; file-based routing keeps the app shell simple |
| **TanStack Query** 5 | Client-side data fetching/caching | De-facto standard for server-state management in React | Automatic caching, refetching, and loading/error states without hand-rolled logic |
| **Tailwind CSS** 3 | Styling | Utility-first, keeps a near-monochrome design system consistent across ~15 panels | No component-library lock-in; design tokens live in one config file |
| **python-jose** | JWT validation | RS256 verification against a JWKS endpoint (OIDC standard) | Interoperates directly with Entra ID without a bespoke session store |
| **structlog** | Structured logging | JSON-line output pairs directly with log aggregation and the OTel pipeline | Context (trace/engagement/run id) is bound once and carried through every log line |
| **OpenTelemetry** + **Prometheus** + **Grafana** | Observability | OTLP is vendor-neutral; Prometheus remote-write supports dynamic scaling (push, not pull) | One Collector is the single fan-out point — services never talk to Prometheus/Grafana directly |
| **Docker Compose** | Local orchestration | Single-host, one-command bootstrap for a multi-service stack (2 databases, 2 APIs, 3 observability services) | Reproducible dev environment; `migrate`/`agent-migrate` one-shot services guarantee schema-before-app ordering |
| **Ruff**, **mypy --strict**, **import-linter** | Static analysis | Fast linting, strict typing, and layering enforcement, all run in CI | Catches boundary violations and type errors before review, not after |

**Alternatives considered and not chosen:** a dedicated vector database (Pinecone, Weaviate,
Qdrant) was passed over in favor of `pgvector` — running one fewer stateful system outweighs
their more advanced ANN indexing at this data scale. A managed LLM orchestration framework
(LangChain agents) was passed over in favor of hand-written LangGraph nodes — an explicit state
machine is easier to reason about and test deterministically than an agent loop with implicit
control flow. `langchain-core` is a direct dependency only for its `RunnableConfig` type
(`application/orchestrator.py`) — the actual model calls never go through a LangChain `ChatModel`
wrapper; they go through LiteLLM directly, per ADR-005 (see [Section 17](#17-architecture-decisions)).

---

## 5. AI Architecture

### Large Language Model

Model access goes through **LiteLLM**, configured in `services/agent-orchestrator/config/litellm.yaml`
and selected via the `AGENT_DEFAULT_MODEL` setting (default alias: `primary-model`). In the
checked-in gateway file that alias currently routes to `openai/gpt-4o`; `fast-model` routes to
`openai/gpt-4o-mini`. Switching providers is still a config edit, not a code change — the Python
nodes never import an OpenAI or Anthropic SDK. The provider credential is `AGENT_LLM_API_KEY` in
`litellm.yaml` (`os.environ/AGENT_LLM_API_KEY`) and is deliberately **not** copied onto the
service `Settings` object, so it is never accidentally logged. Every LLM call in the graph uses
the same client (`LlmClient.complete`) with the configured model and a `max_tokens` ceiling of
1024 — there is no per-node model or token-budget variation today (the `fast-model` alias exists
in config but is not yet wired as a per-node override).

### Prompt Engineering

Prompts are short, role-scoped system instructions, not long few-shot exemplar chains. A
representative sample, paraphrased from the actual node implementations
(`application/nodes.py`):

| Node | System prompt's core instruction |
|---|---|
| `planner` | "Decompose the task into sub-tasks, assign each to a specialist agent, and record their dependency order. Never gather evidence yourself." |
| `retrieval` | "Answer only from the provided passages. If no passage supports an answer, say so explicitly — never answer from prior knowledge." |
| `knowledge_graph` | "Answer relationship questions from graph facts using a parameterized traversal template." |
| `fraud_detection` | "Triage and explain pre-computed anomaly signals — you never compute a fraud score yourself." |
| `sql` | "Select a parameterized query template and bind its parameters. Never author raw SQL." |
| `evaluation` | "Judge whether the narrative directly and specifically answers the task using only what is actually stated in it — never reward speculation or generic language. Respond with ONLY a number from 0.0 to 1.0." |

Two design choices recur across every node: (1) each specialist is explicitly told what it is
*not* allowed to do (the retrieval agent cannot answer from "prior knowledge," the fraud-detection
agent cannot compute its own score) — the prompt enforces the same tool-boundary the tool
registry enforces programmatically; (2) the evaluator's prompt asks for a bare number, not prose,
specifically so the response can be parsed deterministically (a regex extracts the first
floating-point number, clamps it to `[0.0, 1.0]`, and **fails closed to `0.0`** if nothing
parses — an unparseable evaluation is treated as "not grounded," never silently ignored).

### System Prompt & Grounding

The Ray's direct-answer path is grounded in `ray_reference.py` — a hand-authored,
continuously updated description of the platform's *actual* current capabilities. Representative
lines, quoted directly from that file:

> "Documents & Evidence: upload a document (any engagement member can), generate semantic
> embeddings for it, then keyword or semantic search across all uploaded evidence."
>
> "Findings: draft a finding (Auditor, FraudAnalyst, or ComplianceManager can draft); an Auditor
> or FraudAnalyst must then confirm or reject it — every finding requires this human sign-off
> before it counts for anything."
>
> "Risk & Anomalies: paste/import transactions, run the rule-engine anomaly scan (Benford's Law
> deviation, duplicate-payment matching, threshold/round-dollar detection), compute the ML risk
> score ensemble (Isolation Forest + HDBSCAN cohort clustering + graph centrality), and confirm or
> dismiss each flagged anomaly."

This exists to solve a specific, observed failure mode: an LLM asked "what can you do?" will
happily describe designed-but-unbuilt roadmap features as if they already ship. Grounding the
answer path in a hand-maintained, accurate capability list closes that gap.

### Few-Shot Prompting & Chain of Thought

**Not used, by design.** No node's prompt includes few-shot exemplars or an explicit
chain-of-thought scratchpad. The reasoning structure comes from the *graph* itself — decomposing a
task into a plan, dispatching bounded specialists, and running a separate evaluator call — rather
than from asking one model call to reason step-by-step internally. This is a deliberate
architectural choice: a wrong intermediate step is visible and correctable at a node boundary,
where an internal chain-of-thought is not.

### Tool Calling & the Least-Privilege Tool Registry

Every tool a node can call is gated by a static `(tool, role)` registry
(`application/tool_registry.py`) — a role attempting to call a tool it isn't listed for is denied
before the call reaches any backing API. Concrete entries from the actual registry:

| Tool | Allowed role(s) | Write? |
|---|---|---|
| `hybrid_search` | `retrieval` only | No |
| `graph_traverse` | `knowledge_graph` only | No |
| `get_anomaly_cluster` | `fraud_detection` only | No |
| `get_confirmed_findings` | `report_generation` only | No |
| `submit_finding_draft` | `retrieval`, `sql`, `knowledge_graph`, `fraud_detection` | **Yes** |
| `import_transactions`, `run_risk_scan`, `compute_risk_scores`, `resolve_vendors`, `generate_report`, `generate_embeddings` | `ray_actions` only | **Yes** |

The Ray's direct-action dispatcher (`ray_actions`) is deliberately the *only* role
authorized for the six data-mutating actions a chat message can trigger directly — no investigation
specialist can call `run_risk_scan` itself, only draft a finding referencing what the rule engine
already found.

### Agent Architecture

Two distinct agent surfaces exist, deliberately separated by responsibility:

1. **`RayChatService`** — a lightweight conversational layer. One router LLM call per user
   message returns a single JSON decision among three outcomes: `"answer"` (respond directly,
   grounded in `ray_reference.py`), `"action"` (invoke exactly one of the six real backend
   actions above), or `"investigate"` (hand off to the full investigation graph, for a request
   that needs multi-step evidence gathering or could produce a finding requiring sign-off). If the
   model's response isn't valid JSON, the router falls back to the `"answer"` path rather than
   guessing at an action.
2. **The LangGraph investigation runtime** — the 9-role, 11-node state machine described in
   [Section 3](#3-system-architecture): an input guardrail, a planner, a dispatched subset of
   four evidence specialists (`retrieval`, `sql`, `knowledge_graph`, `fraud_detection`), a
   `context_engineering` node that assembles their output into one evidence context, an
   `evaluation` node, an output guardrail, a human-in-the-loop interrupt, and a final
   `report_generation` node.

### Memory

Conversational history for the Ray is persisted per-user, per-engagement in `agent.messages`
(Row-Level Security scoped to `user_id`, so a teammate's conversation is never visible to another
user). The LangGraph runtime's own state is checkpointed per run in durable Postgres —
`AsyncPostgresSaver` in the `agent_checkpoints` schema (see [Section 3](#3-system-architecture));
in-memory is only a loud fallback if Postgres is unreachable at startup, so a run paused for
human review survives a process restart.

### Planning & Reasoning

The `planner` node produces the initial plan and decides which of the four specialists the task
actually needs — it never dispatches all four unconditionally. A bounded re-plan ceiling
(`AGENT_MAX_REPLANS`, default 2) caps how many times the `evaluation` node can send the run back
to `planner` for revision before the graph gives up with `cannot_conclude` rather than looping
indefinitely.

### Reflection & Evaluation

The `evaluation` node is a genuine second, independent LLM call — not a heuristic — scoring
whether `context_engineering`'s assembled evidence actually and specifically supports the task, on
a `0.0`–`1.0` scale, using only what the evidence states. An empty context short-circuits to
`0.0` without spending a model call. This groundedness check runs on the assembled evidence before
the *final* answer is produced — it gates whether the run proceeds to the output guardrail, replans,
or gives up, not a post-hoc audit of an already-delivered answer.

### Knowledge Retrieval, Context Injection & Response Generation

Evidence specialists call the same underlying capabilities the UI itself uses — hybrid search,
graph traversal, anomaly/risk lookups — through the tool registry above, so each node's authority
never exceeds what its role is explicitly granted. `context_engineering` is the seam where each
specialist's raw output (search passages, graph facts, anomaly/risk data) is assembled into one
coherent evidence context before the evaluator scores it and, eventually, `report_generation`
writes the final, evidence-cited narrative. The agent runtime never writes directly into the
`findings` table itself — a human confirms the output into a real Finding through `apps/api`'s own
reporting endpoints.

---

## 6. Embedding Model

| Property | Value |
|---|---|
| Model | `BAAI/bge-m3` (via `sentence-transformers`) |
| Embedding dimensions | 1024 (fixed; stored as `vector(1024)` in pgvector) |
| Inference location | In-process, CPU-only (no GPU dependency, no external embedding API) |
| Concurrency handling | Offloaded to a thread pool (`anyio.to_thread.run_sync`) so embedding inference never blocks the FastAPI event loop |
| Normalization | Embeddings are L2-normalized at generation time (`normalize_embeddings=True`) |

**Chunking strategy** (`ingestion/application/chunking.py`): paragraph-based, not fixed-size —
blank-line-delimited paragraphs are the primary split boundary and are never broken up unless they
exceed the word budget:

- **Target size:** 375 words per chunk (chosen to approximate roughly 500 tokens at a ~0.75
  tokens-per-word rule of thumb)
- **Minimum size:** 40 words — a trailing fragment below this is merged into its predecessor
  rather than indexed alone
- **Overlap:** 12% of the target word count, applied only when an oversized paragraph must be
  split internally
- **Character offsets:** exact for untouched paragraphs; approximate for paragraphs that were
  split

**Why this approach:** paragraph boundaries are natural semantic units in audit documents
(policies, contracts, memos); a pure fixed-token sliding window would routinely cut sentences and
clauses mid-thought, which is exactly what evidence citations cannot afford to do.

**Alternatives considered:** naive fixed-token chunking (rejected — worse citation quality),
sentence-window chunking (rejected — more complex than needed for structured audit documents at
current scale). **Cost/latency:** embedding is synchronous by default from the UI — the Evidence
panel's "Generate embeddings" button calls `POST .../documents/{id}/embeddings` (201) and holds
the request open (the first call in a fresh process loads the BGE-M3 model, which can take
minutes); an async job is available per document (`POST .../embeddings/jobs` → 202, pollable,
with per-document history) and is what the seed script uses. Images and scanned documents go through the Tesseract OCR adapter
(`ingestion/infrastructure/ocr.py`); if OCR is unavailable the document fails loudly rather than being indexed empty.

---

## 7. Vector Database

`pgvector` runs inside the same PostgreSQL instance as every other table — there is no separate
vector database process to operate.

**Why a vector store is needed:** keyword search alone misses paraphrased or conceptually related
evidence ("segregation of duties" vs. "one person shouldn't approve and pay the same invoice");
semantic similarity search closes that gap.

**Similarity search implementation** (`retrieval/infrastructure` embedding index):

```sql
SELECT c.id, c.document_id, c.engagement_id, c.text,
       1 - (e.embedding <=> CAST(:query_embedding AS vector)) AS similarity
FROM retrieval.chunk_embeddings e
JOIN ingestion.chunks c ON c.id = e.chunk_id
WHERE e.engagement_id = :engagement_id AND e.model_id = :model_id
ORDER BY e.embedding <=> CAST(:query_embedding AS vector)
LIMIT :limit
```

- **Distance operator:** `<=>` (pgvector's HNSW-indexed distance operator); reported similarity is
  `1 - distance`.
- **Index tuning:** `SET LOCAL hnsw.ef_search = 40` biases the query toward interactive-search
  latency over maximum recall.
- **Storage key:** composite primary key `(chunk_id, model_id)` — re-embedding with a new model
  adds new rows rather than overwriting old vectors, so a model upgrade doesn't require a
  synchronized cutover.
- **Retrieval:** top-K only (`limit`, 1–100, default 20); no metadata pre-filtering beyond
  `engagement_id` and `model_id` today.

**Keyword leg** (separate endpoint, Postgres full-text search):

```sql
SELECT id, document_id, engagement_id, text,
       ts_rank_cd(search_vector, websearch_to_tsquery('english', :query)) AS rank
FROM ingestion.chunks
WHERE engagement_id = :engagement_id
  AND search_vector @@ websearch_to_tsquery('english', :query)
ORDER BY rank DESC
LIMIT :limit
```

**On hybrid search:** the keyword and semantic legs are fused by reciprocal rank fusion
(`GET /search/hybrid`, k=60 by default) into the one search the UI, the BFF, and the agent's
retrieval tool all use by default. The legs remain independently callable (`GET /search` and
`GET /search/semantic`) when a caller wants one leg only.

**Why `pgvector` over a dedicated vector database** (Pinecone, Weaviate, Qdrant, FAISS): at this
engagement's data scale, operating one fewer stateful service outweighs the more advanced
ANN-indexing options a dedicated vector database would offer, and transactional consistency
between a chunk's metadata and its embedding comes for free in the same database and the same
Row-Level Security policy.

---

## 8. Retrieval-Augmented Generation (RAG)

**Offline / ingestion pipeline:** document upload → SHA-256 content-hash dedup check → parse (text
extraction) → paragraph-aware chunking → chunk rows written to `ingestion.chunks` (with a
generated `tsvector` column for keyword search) → a separate, explicit embedding step
(`POST .../documents/{id}/embeddings`) generates and stores vectors in `retrieval.chunk_embeddings`.
Embedding is **not** automatic on upload — it is its own idempotent operation, callable by a user
action, the Ray, or the investigation agent.

**Online / query pipeline:** a query hits the fused hybrid endpoint by default (keyword +
semantic legs combined with reciprocal rank fusion); either leg is callable alone when a
caller wants it. Results are chunks with a relevance/similarity score, `document_id`, and
character offsets, which the caller (UI, Ray, or agent) uses to build citations back to
source text.

**Advantages:** two genuinely independent retrieval legs with different failure modes (keyword
handles exact terminology; semantic handles paraphrase); citations are exact-offset back to source
documents, not paraphrased summaries.

**Limitations:** no re-ranking step, no fused-score weighting beyond RRF. OCR is available for
images/scans via Tesseract (quality depends on scan quality).

**Future improvements:** see [Section 19](#19-future-enhancements).

---

## 9. Fraud Detection & the ML Risk Ensemble

This is one of the platform's most concrete, verifiable subsystems — every threshold and weight
below is quoted directly from `apps/api/src/auditmind_api/risk/application/`.

### The rule engine (`rules.py`) — three forensic-accounting heuristics

**1. Benford's Law leading-digit test.** Computes the Mean Absolute Deviation between each
transaction population's observed leading-digit distribution and Benford's expected
logarithmic distribution:

```
MAD = Σ |observed_freq(d)/n − log₁₀(1 + 1/d)|  for d in 1..9,  divided by 9
```

- **Minimum sample size:** 50 transactions — an explicitly documented simplification; the
  original Nigrini methodology recommends 300+ for a reliable first-digit test, noted as such in
  the code's own comments.
- **Thresholds:** `MAD < 0.012` → no anomaly; `0.012 ≤ MAD < 0.015` → **MEDIUM** severity;
  `MAD ≥ 0.015` → **HIGH** severity.

**2. Duplicate-payment detection.** Matches transactions by normalized (trimmed, case-folded)
exact vendor-name equality within a proximity window (default 3 days). Same-day duplicates are
**HIGH** severity; duplicates within the 3-day window are **MEDIUM**. This is exact-match, not
fuzzy/edit-distance matching.

**3. Threshold structuring & round-dollar detection.** Flags amounts just below a $10,000
structuring threshold (the $9,500–$9,999 band) as **HIGH** severity, and flags round-thousand
amounts (multiples of $1,000, ≥ $1,000) as **LOW** severity — the classic "kept it under the
reporting threshold" and "round numbers are suspicious in real invoicing data" heuristics.

### The ML ensemble (`ml_signals.py`, `combiner.py`) — three learned signals

| Signal | Algorithm & hyperparameters | Minimum sample size | Output |
|---|---|---|---|
| Isolation Forest | `contamination="auto"`, `random_state=42` | 10 transactions | Min-max normalized to `[0, 100]`, higher = more anomalous |
| HDBSCAN cohort clustering | `min_cluster_size=5` | 10 transactions | Boolean noise flag (`label == -1` = doesn't fit any cohort) |
| Vendor-tenure graph centrality | `100.0 × (1 − min(vendor_txn_count, 10) / 10)` | — | 100 for a brand-new one-off vendor, scaling to 0 once a vendor has 10+ transactions |

Below the 10-transaction floor, Isolation Forest and HDBSCAN both return an empty signal rather
than a fabricated score — the combiner renormalizes around whatever signals are actually present.

### The combiner — fixed weighted-linear formula

```python
_WEIGHTS = {
    "rule_engine": 0.40,
    "isolation_forest": 0.30,
    "hdbscan_cohort": 0.15,
    "graph_centrality": 0.15,
}
final_score = Σ(weight × signal_value) / Σ(weight for signals actually present)
```

Weighted-*linear*, not weighted-logistic, by deliberate choice — documented in the code as: "an
auditor can reweight per engagement and understand exactly what changed" with a linear model in a
way a logistic one obscures. **Per-engagement reweighting is not implemented** — the weights above
are fixed constants today, a stated, acknowledged gap, not a hidden one.

### Model validation (`GET /v1/engagements/{id}/risk/model-validation`)

The platform validates its own ML signals rather than only reporting their output:

- **Cross-validation:** 5-fold stratified k-fold (`StratifiedKFold`, `shuffle=True`,
  `random_state=42`) reporting ROC-AUC mean/std, precision@p90, and recall@p90 for the Isolation
  Forest signal.
- **Cluster-stability analysis:** 15 bootstrap resamples of HDBSCAN, reporting noise-fraction
  mean/std and cluster-count mean/std.
- **Combiner ablation:** each signal's weight is independently zeroed and the remaining weights
  renormalized, then the combined ROC-AUC is recomputed — reporting the delta versus the
  full-ensemble baseline, so it's visible exactly how much each signal actually contributes.
- **The ground-truth caveat, stated honestly:** there is no independently labeled fraud ground
  truth in this demo dataset. Every metric above uses the rule engine's own flagged anomalies as a
  proxy positive label. A strong ROC-AUC here is evidence the ML signals *agree with the rule
  engine's notion of anomalous* — internal ensemble consistency — not proof of real-world
  fraud-detection accuracy against unseen fraud patterns.

### Vendor entity resolution (`kg` context)

Matching is **deterministic normalization, not fuzzy matching**:

```python
def normalize_vendor_name(raw_name: str) -> str:
    return unicodedata.normalize("NFKC", raw_name).strip().casefold()
```

Every transaction's vendor name is normalized to this canonical key; all transactions sharing a
key resolve to one vendor node in Neo4j (`MERGE`, so re-running is idempotent). The *first*
transaction's original spelling becomes the display name — deterministic, so re-running the
resolution never changes which spelling is shown. "Acme Inc.", "ACME INC", and "acme inc" all
resolve to the same vendor; "Acme Incorporated" would not, since normalization does not strip or
expand legal-entity suffixes. This is a stated trade-off: correctness and predictability over
fuzzy-match recall.

---

## 10. Data Pipeline

1. **Ingestion:** upload → content-hash dedup → parse → chunk (see [Section 6](#6-embedding-model))
2. **Validation:** upload size checked against `AUDITMIND_MAX_UPLOAD_SIZE_BYTES` before the file is
   read into memory; every request body is validated by Pydantic schemas at the interface layer
3. **Transformation:** paragraph-aware chunking with character-offset tracking
4. **Embedding generation:** explicit, idempotent, per-document endpoint (BGE-M3, CPU, thread-pooled)
5. **Storage:** Postgres (`ingestion.chunks`, `retrieval.chunk_embeddings`), Neo4j (resolved vendor
   entities), filesystem blob storage (`AUDITMIND_BLOB_STORAGE_ROOT`) for original files and
   generated PDFs
6. **Retrieval:** keyword and semantic search endpoints, engagement-scoped by RLS
7. **Caching:** JWKS signing keys (60-minute TTL); no data-layer cache beyond Postgres's own
   connection pooling and query planning
8. **Monitoring:** OpenTelemetry counters increment on ingestion, finding creation, anomaly
   detection, and risk scoring (see [Section 3 — Monitoring Architecture](#3-system-architecture))

---

## 11. API Documentation

All endpoints are versioned under `/v1`. Every route (except `/healthz`) requires a valid bearer
token; every engagement-scoped route additionally requires active membership on that engagement,
re-checked against the database on every request (see [Section 13](#13-security)).

### `apps/api` — Identity

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/auth/register` | Self-service signup (201) |
| `POST` | `/v1/auth/login` | Email/password sign-in |
| `GET` | `/v1/me` | Current caller's identity (subject, roles, tenant) |
| `GET` | `/v1/me/engagements` | Caller's engagement memberships |
| `GET` | `/v1/engagements/{engagement_id}` | Engagement name + caller's role |
| `GET` | `/v1/engagements/{engagement_id}/membership` | Caller's role on this engagement |
| `GET` | `/v1/engagements/{engagement_id}/members` | Full member roster |

### `apps/api` — Ingestion

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/engagements/{engagement_id}/documents` | Upload a document (201) |
| `GET` | `/v1/engagements/{engagement_id}/documents` | List documents |
| `GET` | `/v1/engagements/{engagement_id}/documents/{document_id}/chunks` | List a document's chunks with offsets |
| `GET` | `/v1/engagements/{engagement_id}/pipeline-runs` | List saved ingestion pipeline runs (newest first) |
| `GET` | `/v1/engagements/{engagement_id}/pipeline-runs/{run_id}` | One pipeline run (stage, row counts, error) |
| `GET` | `/v1/engagements/{engagement_id}/documents/{document_id}/lineage` | A document's provenance: upload → parse → chunk → embed steps |

### `apps/api` — Xero Sync (Wave 2: live sync, read-first + continuous monitoring)

> Built, not yet live. The connector, OAuth2 flow, incremental sync,
> reconciliation proof, continuous monitoring, exception queue, weekly digest
> and scheduled jobs are implemented and tested — but no Xero developer
> credentials exist yet and no live sync has ever run. Until the credentials
> are created and the first live connect + sync runs, the product honestly
> reports `live_sync: "not_wired"`. Full architecture, limits, runbook and the
> exact Xero developer-portal steps: [`docs/xero-sync-wave2.md`](docs/xero-sync-wave2.md).

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/engagements/{engagement_id}/xero/connection` | Connection state (configured / connected / tenant / token health / tier / lock dates / daily budget) |
| `POST` | `/v1/engagements/{engagement_id}/xero/connect` | Starts the OAuth2 flow (PKCE S256); 503 when unconfigured |
| `POST` | `/v1/engagements/{engagement_id}/xero/callback` | Completes the flow (`code` + `state` + optional `tenant_id`) |
| `POST` | `/v1/engagements/{engagement_id}/xero/disconnect` | Deletes tokens, disables jobs, keeps history |
| `PATCH` | `/v1/engagements/{engagement_id}/xero/tier` | Sets the operator-declared tier (`unknown` / `starter` / `standard` / `premium`) |
| `POST` | `/v1/engagements/{engagement_id}/xero/sync` | Incremental sync + monitoring pass; returns the run with its reconciliation proof |
| `GET` | `/v1/engagements/{engagement_id}/xero/sync-runs` | Sync-run history (newest first) |
| `GET` | `/v1/engagements/{engagement_id}/xero/sync-runs/{run_id}` | One run (404 when it belongs to another engagement) |
| `POST` | `/v1/engagements/{engagement_id}/xero/monitoring/run` | Standalone monitoring re-scan |
| `GET` | `/v1/engagements/{engagement_id}/xero/monitoring/queue` | Risk-ranked open exception queue with cost of waiting (ACFE benchmark) |
| `GET` / `POST` | `/v1/engagements/{engagement_id}/xero/monitoring/digests` | Weekly digest history / generate the weekly digest (max 25 shown) |
| `GET` | `/v1/engagements/{engagement_id}/xero/jobs` | Scheduled-job queue with retry state |
| `POST` | `/v1/engagements/{engagement_id}/xero/jobs/run-due` | Executes the due jobs (deployment cron target) |
| `GET` | `/v1/engagements/{engagement_id}/xero/setup` | Setup checklist: configured here vs what the operator must create in the developer portal |
| `POST` | `/v1/xero/webhooks` | Public, HMAC-verified; enqueues a sync job only (401 on a bad signature) |

Read-first only: contacts, accounts, invoices, bills, bank transactions and
trial balance via `If-Modified-Since` + per-resource watermarks — never a full
re-pull. The Journals endpoint is never called (premium/Advanced-tier only);
bank reconciliation stays inside Xero; lock dates are read and surfaced.
Every sync re-runs the Risk rule engine automatically and produces a
reconciliation proof (counts + trial-balance debits = credits) stored with the
run. See [`docs/xero-sync-wave2.md`](docs/xero-sync-wave2.md).

### `apps/api` — Retrieval

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/engagements/{engagement_id}/search` | Keyword (full-text) search |
| `GET` | `/v1/engagements/{engagement_id}/search/semantic` | Vector similarity search |
| `GET` | `/v1/engagements/{engagement_id}/search/hybrid` | Fused hybrid search (reciprocal rank fusion, k=60 by default) |
| `POST` | `/v1/engagements/{engagement_id}/documents/{document_id}/embeddings` | Generate embeddings for a document (201, idempotent) — synchronous; this is what the Evidence panel's "Generate embeddings" button calls |
| `POST` | `/v1/engagements/{engagement_id}/documents/{document_id}/embeddings/jobs` | Start an async embedding job for a document (202, pollable) |
| `GET` | `/v1/engagements/{engagement_id}/documents/{document_id}/embedding-jobs` | List a document's embedding-job history (newest first) |
| `GET` | `/v1/engagements/{engagement_id}/documents/{document_id}/embedding-jobs/{job_id}` | One embedding job (status, embedded count, error) |

### `apps/api` — Risk

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/engagements/{engagement_id}/transactions` | Bulk-import transactions (201) |
| `GET` | `/v1/engagements/{engagement_id}/transactions` | List transactions |
| `POST` | `/v1/engagements/{engagement_id}/risk/scan` | Run the 3-rule engine (201, idempotent) |
| `GET` | `/v1/engagements/{engagement_id}/anomalies` | List anomalies |
| `GET` | `/v1/engagements/{engagement_id}/anomalies/{anomaly_id}` | One anomaly |
| `POST` | `/v1/engagements/{engagement_id}/anomalies/{anomaly_id}/disposition` | Set anomaly status (Auditor/Fraud Analyst only) |
| `POST` | `/v1/engagements/{engagement_id}/risk/score` | Run the ML ensemble (201, idempotent) |
| `GET` | `/v1/engagements/{engagement_id}/risk-scores` | List risk scores |
| `GET` | `/v1/engagements/{engagement_id}/risk/model-validation` | Cross-validated model metrics — ROC-AUC, precision/recall@p90, cluster stability, per-signal ablation (see [Section 9](#9-fraud-detection--the-ml-risk-ensemble)) |
| `GET` | `/v1/engagements/{engagement_id}/data-quality-reports` | List persisted data-quality reports (one per transaction import, newest first) |
| `GET` | `/v1/engagements/{engagement_id}/data-quality-reports/{report_id}` | One data-quality report, including per-record issues |

### `apps/api` — Knowledge Graph

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/engagements/{engagement_id}/knowledge-graph/resolve` | Resolve vendors into Neo4j (201, idempotent) |
| `GET` | `/v1/engagements/{engagement_id}/knowledge-graph/vendors` | List vendors with aggregate stats |
| `GET` | `/v1/engagements/{engagement_id}/knowledge-graph/vendors/{vendor_id}` | Vendor 360° view |
| `GET` | `/v1/engagements/{engagement_id}/knowledge-graph/graph?limit=200&types=vendor,document` | Animated graph as nodes + edges (max 200 nodes, deterministic cap; `source` is `neo4j` or `postgres-fallback`) — see [docs/engineering/KNOWLEDGE_GRAPH.md](docs/engineering/KNOWLEDGE_GRAPH.md) |
| `GET` | `/v1/engagements/{engagement_id}/knowledge-graph/nodes/{node_type}/{node_id}/lineage` | One node's lineage chain (document → chunk → embedding → finding → report, or the equivalent chain for the other types) |

### `apps/api` — Reporting

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/engagements/{engagement_id}/findings` | Create a draft finding (201) |
| `GET` | `/v1/engagements/{engagement_id}/findings` | List findings |
| `GET` | `/v1/engagements/{engagement_id}/findings/{finding_id}` | One finding |
| `POST` | `/v1/engagements/{engagement_id}/findings/{finding_id}/evidence` | Attach an evidence citation (201) |
| `GET` | `/v1/engagements/{engagement_id}/findings/{finding_id}/evidence` | List a finding's evidence |
| `POST` | `/v1/engagements/{engagement_id}/findings/{finding_id}/confirm` | Confirm (Auditor/Fraud Analyst only) |
| `POST` | `/v1/engagements/{engagement_id}/findings/{finding_id}/reject` | Reject with reason (Auditor/Fraud Analyst only) |
| `POST` | `/v1/engagements/{engagement_id}/reports` | Generate a report from confirmed findings (201) |
| `GET` | `/v1/engagements/{engagement_id}/reports` | List reports |
| `GET` | `/v1/engagements/{engagement_id}/reports/{report_id}` | One report |
| `GET` | `/v1/engagements/{engagement_id}/reports/{report_id}/pdf` | Download PDF (rendered and cached lazily) |

### `apps/api` — Audit Trail & Investigations

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/engagements/{engagement_id}/audit-events` | Append-only audit history (no write endpoint exists) |
| `POST` | `/v1/engagements/{engagement_id}/investigations` | Open an investigation (201) |
| `GET` | `/v1/engagements/{engagement_id}/investigations` | List investigations |
| `GET` | `/v1/engagements/{engagement_id}/investigations/{investigation_id}` | One investigation |
| `POST` | `/v1/engagements/{engagement_id}/investigations/{investigation_id}/items` | Add a finding/anomaly/transaction to the case (201) |
| `GET` | `/v1/engagements/{engagement_id}/investigations/{investigation_id}/items` | List items in the case |
| `DELETE` | `/v1/engagements/{engagement_id}/investigations/{investigation_id}/items/{item_id}` | Remove an item (204) |
| `POST` | `/v1/engagements/{engagement_id}/investigations/{investigation_id}/close` | Close with a documented conclusion (Auditor/Fraud Analyst only) |

### `services/agent-orchestrator`

Routes are declared inline in `main.py` (not yet decoupled into per-context `router.py` files the
way `apps/api` is).

| Method | Path | Description |
|---|---|---|
| `GET` | `/healthz`, `/readyz` | Liveness / readiness |
| `GET` | `/v1/me` | Current caller's identity |
| `POST` | `/v1/engagements/{engagement_id}/agent-runs` | Start an investigation run (201) |
| `GET` | `/v1/engagements/{engagement_id}/agent-runs` | List runs |
| `GET` | `/v1/engagements/{engagement_id}/agent-runs/{run_id}` | One run |
| `GET` | `/v1/engagements/{engagement_id}/agent-runs/{run_id}/hitl-interrupts` | List a run's open human-review checkpoints |
| `POST` | `/v1/engagements/{engagement_id}/agent-runs/{run_id}/hitl-interrupts/{interrupt_id}/resolve` | Resolve a checkpoint and resume the graph (role-gated) |
| `POST` | `/v1/engagements/{engagement_id}/ray/messages` | Send a chat turn (201, role-gated — a message can trigger a real action) |
| `GET` | `/v1/engagements/{engagement_id}/ray/messages` | List the caller's own conversation (RLS-scoped to `user_id`) |
| `POST` | `/v1/engagements/{engagement_id}/ray/messages/{message_id}/resolve` | Resolve a Ray-initiated human-review checkpoint (role-gated) |
| `GET` | `/v1/engagements/{engagement_id}/evaluation/metrics` | Aggregate run/HITL statistics — see [Section 16](#16-testing) note on what this is and isn't |
| `POST` | `/v1/prompts` | Create a new draft prompt version for a role (201; Auditor/ComplianceManager JWT roles only — prompt versions are global-by-role, not engagement-scoped) |
| `GET` | `/v1/prompts` | List stored prompt versions, newest first (optional `?role=<role>`) |
| `GET` | `/v1/prompts/{version_id}` | One stored prompt version |
| `POST` | `/v1/prompts/{version_id}/promote` | Make a version the role's active one (archives the previous active version) |
| `POST` | `/v1/prompts/{version_id}/rollback` | Make an older version active again (archives the current active one) |
| `POST` | `/v1/engagements/{engagement_id}/evals/run` | Run deterministic citation-hygiene evals over supplied cases and persist the run (201) |
| `GET` | `/v1/engagements/{engagement_id}/evals/runs` | List the engagement's persisted eval runs (newest first) |
| `GET` | `/v1/engagements/{engagement_id}/evals/runs/{run_id}` | One persisted eval run |
| `POST` | `/v1/guardrails/test` | Scan one text with the same deterministic injection/PII scanners the graph guardrails use — no model call, no persistence |

### Backend-for-Frontend (`apps/web/src/app/api/bff/`)

The browser only ever calls same-origin BFF routes, which hold the bearer token server-side and
proxy to the two backend services. **Note:** the standalone `agent-runs` / `hitl-interrupts` BFF
proxy routes were removed during a cleanup pass — they had zero callers in the frontend, since the
UI's actual human-in-the-loop resolution path goes through Ray's own
`ray/messages/{id}/resolve` endpoint instead:

```
/api/bff/engagements
/api/bff/engagements/[engagementId]
/api/bff/engagements/[engagementId]/documents
/api/bff/engagements/[engagementId]/documents/[documentId]/embeddings
/api/bff/engagements/[engagementId]/documents/[documentId]/embedding-jobs
/api/bff/engagements/[engagementId]/documents/[documentId]/embedding-jobs/[jobId]
/api/bff/engagements/[engagementId]/documents/[documentId]/lineage
/api/bff/engagements/[engagementId]/pipeline-runs
/api/bff/engagements/[engagementId]/pipeline-runs/[runId]
/api/bff/engagements/[engagementId]/search
/api/bff/engagements/[engagementId]/search/hybrid
/api/bff/engagements/[engagementId]/findings
/api/bff/engagements/[engagementId]/reports
/api/bff/engagements/[engagementId]/reports/[reportId]/pdf
/api/bff/engagements/[engagementId]/transactions
/api/bff/engagements/[engagementId]/anomalies
/api/bff/engagements/[engagementId]/anomalies/[anomalyId]/disposition
/api/bff/engagements/[engagementId]/risk-scores
/api/bff/engagements/[engagementId]/risk/scan
/api/bff/engagements/[engagementId]/risk/score
/api/bff/engagements/[engagementId]/risk/model-validation
/api/bff/engagements/[engagementId]/data-quality-reports
/api/bff/engagements/[engagementId]/data-quality-reports/[reportId]
/api/bff/engagements/[engagementId]/knowledge-graph/resolve
/api/bff/engagements/[engagementId]/knowledge-graph/vendors
/api/bff/engagements/[engagementId]/knowledge-graph/vendors/[vendorId]
/api/bff/engagements/[engagementId]/investigations
/api/bff/engagements/[engagementId]/evaluation
/api/bff/engagements/[engagementId]/evals/run
/api/bff/engagements/[engagementId]/evals/runs
/api/bff/engagements/[engagementId]/evals/runs/[runId]
/api/bff/engagements/[engagementId]/prompts
/api/bff/engagements/[engagementId]/prompts/[promptId]
/api/bff/engagements/[engagementId]/prompts/[promptId]/promote
/api/bff/engagements/[engagementId]/prompts/[promptId]/rollback
/api/bff/engagements/[engagementId]/guardrails/test
/api/bff/engagements/[engagementId]/members
/api/bff/engagements/[engagementId]/ray/messages
/api/bff/engagements/[engagementId]/ray/messages/[messageId]/resolve
/api/bff/session
/api/bff/system/health
```

### Conventions

- **Status codes:** `200`/`201` on success, `204` on delete, `401` (no/invalid token), `403`
  (role or membership check failed), `404` (not found or not in this engagement — the two are
  deliberately indistinguishable to the caller), `422` (Pydantic validation failure).
- **Response format:** JSON bodies matching Pydantic response schemas; FastAPI's automatic
  OpenAPI docs are available at `/docs` on each service.
- **Pagination:** simple `limit` parameter (1–100, default 20) on list/search endpoints; no
  cursor/offset pagination implemented yet.
- **Versioning:** a single `/v1` prefix; no versioning strategy beyond that has been needed yet.

---

## 12. Database Design

PostgreSQL 16 with the `pgvector` extension, one schema per bounded context. All timestamps are
`TIMESTAMPTZ DEFAULT now()`; all primary keys are UUIDs.

### `identity` schema

| Table | Key columns | Notes |
|---|---|---|
| `users` | `id` (PK), `entra_object_id` (unique), `display_name`, `email`, `created_at` | One row per Entra identity, JIT-provisioned on first sign-in |
| `engagement_members` | `(engagement_id, user_id)` composite PK, `role`, `granted_at` | FK to `identity.engagements`; RLS restricts `SELECT` to the caller's own membership rows |

Example RLS policy (`engagement_members`), applied with `FORCE ROW LEVEL SECURITY` so it applies
even to the table owner:

```sql
CREATE POLICY engagement_members_self_only ON identity.engagement_members
FOR SELECT
USING (user_id = current_setting('app.current_user_id', true)::uuid);
```

### `ingestion` schema

| Table | Key columns | Notes |
|---|---|---|
| `documents` | `id` (PK), `engagement_id` (FK, indexed), `sha256_hash`, `storage_uri`, `status`, `duplicate_of` (self-FK) | `status` tracks received → parsed → chunked; dedup via `sha256_hash` |
| `chunks` | `id` (PK), `document_id` (FK, indexed), `engagement_id` (denormalized FK, indexed), `chunk_index`, `text`, `char_start`, `char_end`, `search_vector` (generated `tsvector`, GIN-indexed) | `engagement_id` is denormalized onto the chunk row specifically so RLS is a single-hop check, not a join through `documents` |
| `pipeline_runs` | `id` (PK), `engagement_id` (FK, indexed), `document_id` (FK, nullable, indexed), `status`, `stage`, `rows_in`, `rows_deduped`, `chunks_created`, `error`, `started_at`, `finished_at` | One saved row per ingestion run (migration `d3a70001de01`); `stage` tracks received → parsed → chunked |

### `retrieval` schema

| Table | Key columns | Notes |
|---|---|---|
| `chunk_embeddings` | `(chunk_id, model_id)` composite PK, `engagement_id` (denormalized), `embedding vector(1024)` | Composite key means a model upgrade adds rows rather than overwriting; upsert is `ON CONFLICT (chunk_id, model_id) DO NOTHING` |
| `embedding_jobs` | `id` (PK), `engagement_id` (FK, indexed), `document_id` (FK), `status` (`pending`/…), `embedded_count`, `error`, `created_at`, `finished_at` | One row per async embedding job (migration `d3a70002de02`); RLS-scoped to the engagement |

### `risk` schema

| Table | Key columns | Notes |
|---|---|---|
| `data_quality_reports` | `id` (PK), `engagement_id` (FK, indexed), `batch_id`, `total_records`, `error_count`, `warning_count`, `is_valid`, `issues` (JSONB), `created_by`, `created_at` | One persisted report per transaction import (migration `d3a70001de01`); `issues` holds the per-record problems |

### `agent` schema (agent-orchestrator)

| Table | Key columns | Notes |
|---|---|---|
| `prompt_versions` | `id` (PK), `role`, `version`, `content`, `model_alias` (default `primary-model`), `status` (`draft`/`active`/archived), `created_by`, `created_at`, `promoted_at` | Versioned system prompts per agent role (migration `d3a70003de03`); at most one `active` version per role (partial unique index) |
| `eval_runs` | `id` (PK), `engagement_id` (FK, indexed), `status`, `case_count`, `pass_count`, `aggregate` (JSONB), `created_by`, `created_at` | Persisted deterministic eval runs (migration `d3a70003de03`) |

### `agent_checkpoints` schema (agent-orchestrator)

Created by migration `d3a70004de04` as the home for the durable LangGraph checkpointer. The
checkpointer's tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`,
`checkpoint_migrations`) are created and owned by `AsyncPostgresSaver.setup()` itself, not by
the migration. No RLS on this schema: the checkpointer writes through its own `psycopg`
connection, outside SQLAlchemy and outside the `app.current_user_id` session variable, so
isolation is by unguessable `thread_id` (the run UUID) plus the membership re-check on every
start/resume route. The same migration drops the old, never-written `agent.checkpoints` table.

### `reporting` schema

| Table | Key columns | Notes |
|---|---|---|
| `findings` | `id` (PK), `engagement_id` (FK, indexed), `severity`, `status` (draft/confirmed/rejected), `created_by`/`reviewed_by` (FK → `identity.users`), `disposition_reason` | Status transitions only via the confirm/reject endpoints |
| `finding_evidence` | `id` (PK), `finding_id` (FK, indexed), `chunk_id` (FK), `citation_text` | Junction linking a finding to the exact source chunk it cites |
| `reports` | `id` (PK), `engagement_id` (FK, indexed), `version`, `body_markdown`, `exported_uri` (nullable) | `body_markdown` is a snapshot at generation time; `exported_uri` is set lazily on first PDF download, not at generation time |
| `report_findings` | `(report_id, finding_id)` composite PK | Junction: which confirmed findings a given report snapshot includes |

### Row-Level Security pattern (every engagement-scoped table)

19 tables in `apps/api` carry RLS with `FORCE ROW LEVEL SECURITY`: the 18
engagement-scoped tables (`ingestion.documents`, `ingestion.chunks`,
`ingestion.pipeline_runs`, `retrieval.chunk_embeddings`,
`retrieval.embedding_jobs`, `risk.transactions`, `risk.anomalies`,
`risk.risk_scores`, `risk.data_quality_reports`, `reporting.findings`,
`reporting.finding_evidence`, `reporting.reports`, `reporting.report_findings`,
`investigations.investigations`, `investigations.investigation_items`,
`kg.entity_candidates`, `kg.entity_resolution_map`, `audit_trail.events`) plus
`identity.engagement_members` (self-only `SELECT`, not engagement-scoped).
`identity.users`, `identity.tenants` and `identity.engagements` have **no** RLS:
they hold no engagement-scoped rows, the app role holds only `SELECT` (and
`SELECT, INSERT` on `users` for JIT provisioning) on them, and engagement
access is gated by the membership rows themselves. The agent service adds 4
more engagement-scoped RLS tables (`agent.runs`, `agent.hitl_interrupts`,
`agent.messages`, `agent.eval_runs`) plus `agent.prompt_versions` (`USING
(true)`, global-by-role — see its migration). `agent_checkpoints` has no RLS by
an explicit, documented decision: its tables are created lazily at runtime by
the LangGraph checkpointer library, so no migration-time policy can target
them; isolation there is by unguessable `thread_id` (the run UUID) plus the
membership re-check on every start/resume route — see
`docs/engineering/CHECKPOINT_RLS_DECISION.md`.

```sql
CREATE POLICY {table}_engagement_member_only ON {schema}.{table}
FOR SELECT
USING (
  engagement_id IN (
    SELECT engagement_id FROM identity.engagement_members
    WHERE user_id = current_setting('app.current_user_id', true)::uuid
  )
);
```

**Design considerations:** `engagement_id` is intentionally denormalized onto child tables
(`chunks`, `chunk_embeddings`, `finding_evidence`) rather than requiring RLS to join up through a
parent — a single-column, single-table policy is both faster and easier to audit than a
join-based one. The database connects as a least-privilege `auditmind_app` role that has no
`BYPASSRLS` or superuser grant, so isolation cannot be bypassed by an application bug.

---

## 13. Security

### Authentication

OIDC against Microsoft Entra ID. JWT validation (`shared/auth.py`) does the following on every
request:

1. Extract the bearer token from the `Authorization` header
2. Parse the unverified header to read the `kid` (key ID)
3. Fetch the matching signing key from the JWKS endpoint (`AUDITMIND_ENTRA_JWKS_URI`), cached for
   3600 seconds; on a cache miss, refresh once more before rejecting (handles Entra key rotation)
4. Verify the signature (RS256) and validate `iss` (issuer), `aud` (audience), and `exp`
   (expiry, with `AUDITMIND_JWT_LEEWAY_SECONDS` clock-skew tolerance, default 30s) using
   `python-jose`
5. Extract `sub` (subject), `roles`, and `tid` (tenant id) claims

### Authorization (two layers)

1. **Coarse — role check:** `require_role(*allowed_roles)` checks the JWT's `roles` claim.
2. **Fine — engagement membership:** `require_engagement_member(*roles)` re-checks membership
   **against the database**, RLS-filtered by `current_setting('app.current_user_id')`. Engagement
   membership is deliberately never trusted from the JWT alone — a token cannot grant access to an
   engagement the database doesn't currently agree the user belongs to.

### Secrets & configuration

All secrets (Entra credentials, database passwords, Neo4j credentials, the LLM provider API key)
are supplied via environment variables. **There is no secrets-manager integration (Azure Key
Vault, AWS Secrets Manager) yet** — see [Future Enhancements](#19-future-enhancements). No
`.env.example` file currently ships with the repository.

### Input validation

Every request body is validated by Pydantic schemas at the FastAPI interface layer before
reaching application logic; upload size is checked against `AUDITMIND_MAX_UPLOAD_SIZE_BYTES`
before the file is read into memory.

### Rate limiting

**Not implemented.** No `slowapi`/`fastapi-limiter` or equivalent middleware exists in either
backend service today.

### Dev-only auth bypass

If no Entra environment variables are set, JWT validation has nothing to validate against and
auth is effectively open — this is a **local-development-only** posture, gated purely by the
absence of `AUDITMIND_ENTRA_*` configuration, not a feature flag. `apps/web` additionally ships a
`dev-auth.ts` module (enabled via a dev-only environment variable) that mints RS256 tokens with a
throwaway keypair committed to the repo, publishing them at a local JWKS endpoint — this exists so
local development doesn't require a real Entra tenant, and must never be enabled outside local
dev.

### Data protection

Bearer tokens are held server-side in the Next.js BFF and never sent to the browser. The audit
trail table has no `UPDATE`/`DELETE` grant at the database level, so even a compromised
application identity cannot rewrite audit history — only append to it.

### OWASP considerations addressed

Injection (parameterized queries throughout, no string-built SQL), broken access control
(two-layer RBAC + RLS above), sensitive data exposure (tokens never reach the client), security
misconfiguration (least-privilege DB role, `FORCE ROW LEVEL SECURITY` on identity tables).
**Since addressed:** rate limiting (Redis-backed) and dependency vulnerability scanning in CI
(`pip-audit` / `npm audit`), with Dependabot proposing fixes. **Not yet addressed:** a formal security review — see [Future Enhancements](#19-future-enhancements).

---

## 14. Performance

- **Async everywhere:** FastAPI + SQLAlchemy 2.0 async engine + `asyncpg` — no blocking I/O on
  the request path.
- **Thread-pooled ML inference:** embedding generation (`sentence-transformers`) is CPU-bound and
  offloaded via `anyio.to_thread.run_sync` so it doesn't block the event loop for other requests.
- **Idempotent, re-runnable operations:** embedding generation and risk scoring both use
  `ON CONFLICT DO NOTHING` upserts, so re-triggering them (by a retry, the Ray, or the agent)
  is safe and cheap rather than duplicating work.
- **Vector search tuning:** `SET LOCAL hnsw.ef_search = 40` trades a small amount of recall for
  interactive-search latency on every semantic query.
- **Connection pooling:** SQLAlchemy's async engine pool is the only connection-pooling layer;
  there is no external pooler (e.g. PgBouncer) in front of Postgres today.
- **Caching:** JWKS signing keys are cached for 60 minutes; the embedding model is loaded once per
  process and reused (not reloaded per request).
- **What's not yet optimized:** no response streaming, no request-level caching layer (no Redis),
  no batch embedding queue beyond one background job per document (no queue with retries/backoff
  across documents). See [Future Enhancements](#19-future-enhancements).

---

## 15. Deployment

### Local development

```bash
make dev          # Docker services + migrations + demo data seeded + frontend running
make seed-sample   # Load the bundled sample dataset through the real API
make stop          # Stop Docker services (data volumes persist)
make reset-dev      # Wipe local data volumes and start clean
```

### First run — clone to a report in about 15 minutes

Prerequisites: Docker running, Node.js 20+ with npm, Python 3.12. No OpenAI/API key is
needed for the core flow — embeddings are local BGE-M3 and the rule engine + ML ensemble
run in-process. An `AGENT_LLM_API_KEY` (shell or gitignored root `.env`) is only needed
for Ray and investigation-agent LLM calls; without it those return a clear typed
error and everything else still works.

```bash
git clone https://github.com/RameshSTA/auditmind-ai.git
cd auditmind-ai
make dev          # Postgres + Neo4j + migrations + API + agent-orchestrator, then the
                  # frontend at http://localhost:3000 (opens automatically)
```

`make dev` also seeds the demo engagement and personas. Sign in at
http://localhost:3000/login as `dev-auditor@example.dev` with the demo password printed
by the seed step (`AuditMind!Demo2026` — a published demo credential, not a secret).
Then load the real sample dataset — 18 documents and 170 transactions with planted
fraud scenarios — through the API (requires the frontend running, for dev-auth JWKS):

```bash
make seed-sample   # uploads + embeds documents, imports transactions, scans, confirms
                   # one finding from the planted duplicate payment, generates a report
```

Then, in the workspace: Evidence → hybrid-search the invoices; Risk → run the anomaly
scan (it flags the planted Meridian duplicate payment, INV-10456/INV-10461); Findings →
confirm or reject each finding yourself; Reports → download the PDF. Nothing reaches a
report until you confirm it. The first embedding call downloads the BGE-M3 model
weights, so allow several minutes on a cold start; later calls are fast.

### Docker Compose (what `make dev` actually orchestrates)

| Service | Image / Build | Port | Role |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | `5433:5432` | Primary relational + vector store |
| `neo4j` | `neo4j:5-community` | `7474`/`7687` | Knowledge graph |
| `migrate` | `apps/api` Dockerfile | — | One-shot: `alembic upgrade head` before `api` starts |
| `agent-migrate` | `services/agent-orchestrator` Dockerfile | — | One-shot: runs after `migrate` (FKs into `identity.*`) |
| `api` | `apps/api` Dockerfile | `8000` | FastAPI backend |
| `agent-orchestrator` | `services/agent-orchestrator` Dockerfile | `8001` | LangGraph runtime + Ray |
| `otel-collector` | `otel/opentelemetry-collector-contrib` | `4317`/`4318` | Trace/metric fan-out |
| `prometheus` | `prom/prometheus` | `9090` | Metrics store (remote-write) |
| `grafana` | `grafana/grafana` | `3001` | Dashboards |

Both application Dockerfiles are multi-stage, non-root at runtime (`auditmind` user), and build
CPU-only (no CUDA) — `apps/api`'s build stage additionally installs `build-essential` for
`hdbscan`'s native extension.

### Production deployment

**Defined, not yet proven in this repository.** `infra/azure/main.bicep` provisions the stack on
Azure (Container Apps, ACR, Key Vault, PostgreSQL, Redis) and `.github/workflows/cd.yml` builds,
pushes and deploys it; it needs real Azure credentials and a one-time human bootstrap
(`infra/azure/README.md`). No Terraform or Kubernetes manifests exist. The `build-image` CI job
builds the Docker image as a correctness check only. Local/CI target is Docker Compose. See
[Future Enhancements](#19-future-enhancements).

### Environment variables required for any deployment

See each service's `shared/settings.py` for the authoritative list; the load-bearing groups are
Entra ID credentials (`AUDITMIND_ENTRA_*` / `AGENT_ENTRA_*`), database connection (`*_DATABASE_*`),
Neo4j (`AUDITMIND_NEO4J_*`), the LiteLLM config path and default model
(`AGENT_LITELLM_CONFIG_PATH`, `AGENT_DEFAULT_MODEL`), and the OTel exporter endpoint.

---

## 16. Testing

| Suite | Test functions | Status (verified by actually running the suite) |
|---|---|---|
| `apps/api` unit tests | 1126 passed, 1 skipped | ✅ passing (`make test-unit`) — includes the end-to-end smoke test (`test_smoke_main_flow.py`: upload → scan → finding → report on the real sample dataset) and 15 knowledge-graph tests (`test_knowledge_graph_graph.py`: shape, risk derivation, empty engagement, type filter, deterministic cap, Neo4j-down fallback, cache, lineage, 400/404). The 2 skips are pre-existing: the tesseract binary is not installed in this environment |
| `apps/api` integration tests | 132 | Require a live Postgres + Neo4j (via `docker compose`); skipped automatically without one |
| `services/agent-orchestrator` unit tests | 493 | ✅ passing (`make agent-test-unit`) — includes the checkpointer wiring tests |
| `services/agent-orchestrator` integration tests | 11 | Require a live Postgres (and `apps/api`'s identity migration applied first, for FK constraints); the checkpointer restart-proof test additionally needs `AGENT_TEST_CHECKPOINTER_DSN` |
| `apps/web` | 192 | ✅ passing (Vitest: nav + workspace + catalog + query/notebook + charts + governance + component + virtualization + ETL-helper + knowledge-graph layout + AI-tools + Wave 3 panels tests) + `tsc --noEmit`, `next lint`, `next build` all clean |

**Read the headline number correctly:** the 1811 in the badge is unit tests only, as verified
by `make check-all` on 2026-12-12 (1126 `apps/api` + 493 agent-orchestrator + 192 web;
the phase-by-phase notes below were written at 506 + 262 + 100 and are historical; counts are as collected by pytest/Vitest —
parametrization expands a few `def test_` functions). Phase 7 added 36 new test
functions (16 ETL, 12 analytics/ML, 8 agentic) plus 3 web ETL-helper tests. The
animated knowledge graph added 15 API tests and 8 web layout tests. Phase 1
Wave 1 (ingestion hardening + CSV/Excel import + Xero/MYOB connectors) added
65 API tests (24 extraction, 2 EEA, 3 ingestion-service extraction, 4 parser
precedence, 11 file import, 3 file-import router, 14 connectors, 4 connector
router). Phase 1 Wave 2 (AI tools first — reranker + retrieval traces, guarded
LLM client, citation verifier, standing evaluation, per-engagement AI config,
provenance, report eval section) added 27 API tests, 37 agent tests and 9 web
tests. Power Plan Wave 2 (live Xero sync read-first + continuous monitoring)
added 64 API tests (18 domain, 12 client, 20 service, 14 router) and 2 web
tests; the API suite now stands at 608 passed, 2 skipped, and the web suite
at 121 passed. Phase 1 Wave 3 (rules with measured precision, ML explanations + feedback
loop, knowledge-graph tests, reports blocked until signed, hash-chained audit trail,
AU hosting readiness) added 67 API tests, 6 agent tests and 7 web tests.
Integration tests need Docker/Postgres and are not counted in the badge.

```bash
# apps/api
make test-unit          # unit tests only, no database required
make test-integration    # requires a running Postgres + Neo4j
make check               # lint + import-linter + mypy --strict + unit tests — what CI runs

# services/agent-orchestrator
make agent-test-unit
make agent-test-integration
make agent-check
```

**A note on the Evaluation feature specifically:** `evaluation/metrics` is a deterministic
aggregation service (run-status counts, HITL approval-rate with a bootstrap confidence interval,
recent reject/edit reasons) — it is **not** an LLM-judged evaluation of output quality. The one
LLM-as-judge check in the system is the `evaluation` *graph node* described in
[Section 5](#5-ai-architecture), which scores a single run's groundedness, not an aggregate
metric across runs.

**Honest gap:** frontend coverage is Vitest unit tests only (no component or end-to-end
tests), and no coverage-percentage reporting is configured for either Python service.
`import-linter` (layering enforcement) and `mypy --strict` (type safety) substitute for some
of what a broader test suite would otherwise need to catch, but they are not a replacement
for behavioral test coverage on the frontend.

### Phase 7 — the final product build (Spark SQL ETL, gold marts, experiments, serving, kill-switch, agent traces)

- **Data engineering — Spark SQL ETL** (`apps/api/.../etl`, SQL in `apps/api/src/auditmind_api/etl/sql/`):
  pipeline definitions (bronze → silver → gold medallion, Delta Lake style), cron
  schedules with next-run, retry/backoff, per-stage data-quality checks, lineage edges
  into the catalog, run history with durations, and idempotent re-runs. The example
  pipeline `auditmind-medallion` runs the engagement's own documents → chunks →
  transactions → findings through four stored Spark SQL files, visible verbatim via
  `GET /etl/pipelines/{id}/sql/{stage_name}` and in the Pipelines panel's ETL tab.
  **Engine honesty:** if PySpark is installed the runner uses local mode
  (`pyspark-local`); otherwise it executes the *same* SQL text against in-memory
  SQLite seeded from the engagement's projected bronze rows (`sqlite-compat`) —
  the engine is recorded on every run and exposed via `GET /etl/engine`. No live
  Spark cluster exists in this environment and none is claimed. Design doc:
  [docs/engineering/ETL_SPARK.md](docs/engineering/ETL_SPARK.md).
- **Analytics** — `GET /analytics/gold-marts` computes the same gold aggregates live
  (findings by severity, risk by vendor, monthly trends, top findings) for the
  Dashboards panel's gold-mart section.
- **ML/AI** — MLflow-style experiment runs (`risk.experiments`: params/metrics, logging
  after completion rejected), serving endpoints (`risk.model_endpoints`: active needs a
  deployment URL, archived versions cannot be served, active endpoints cannot be
  deleted), a Playground that scores caller-supplied signals through the real ensemble
  combiner, and explainable risk scores (per-model contributions, default weights
  0.40 rule engine / 0.30 isolation forest / 0.15 HDBSCAN cohort / 0.15 graph
  centrality). All in the Models panel (Experiments / Serving / Playground tabs).
- **Governance + security** — finding dispositions are now four-eyes (the author cannot
  confirm their own draft), alongside the pre-existing report four-eyes, access reviews,
  RLS, append-only audit trail, Ray PII redaction, and graph guardrails. New:
  an Admin-only kill-switch (`POST /v1/admin/kill-switch`, Governance panel tab) that
  halts new agent runs, resumes, Ray turns, and LLM calls — it does **not**
  force-kill a graph execution already mid-flight. Open gaps, honestly listed:
  [docs/engineering/GOVERNANCE_GAPS.md](docs/engineering/GOVERNANCE_GAPS.md).
- **Agentic AI at scale** — the 10 LangGraph roles are now explicit definitions
  (`GET /v1/agent-roles`) with per-role versioned prompts; every run persists a step
  trace (`agent.run_steps`: one row per graph node, duration, output keys only —
  values stay in the LangGraph checkpoint), viewable in the Monitoring panel's agent-runs
  section. Design doc: [docs/engineering/AGENTIC_AI.md](docs/engineering/AGENTIC_AI.md).

**Still not done / honest limits:** Docker is not installed in this environment, so
`make dev`, live migrations on real Postgres, live LLM calls, live Neo4j, a live Spark
cluster, and any Azure deployment were **not** run here — the unit suites above were.
The ETL engine is `sqlite-compat` unless PySpark is installed. The two walkthrough
videos are not in the repo (binary, pending a GitHub upload with the correct password).

---

## 17. Architecture Decisions

| Decision | Reason | Alternatives Considered | Trade-off |
|---|---|---|---|
| **Modular monolith for `apps/api`**, not microservices | Eight bounded contexts share a request/response profile and a deployment cadence; hexagonal layering + `import-linter` already gives the extraction seam if one context ever needs to leave | Full microservices per context | Slower to split later than if already separate, but avoids paying a distributed-systems tax (network calls, distributed tracing, service mesh) before any context has actually outgrown the monolith |
| **`services/agent-orchestrator` as a separate deployable** | Long-running LLM calls and LangGraph state have a fundamentally different resource/scaling profile than request/response API traffic | Folding agent logic into `apps/api` as a ninth context | Two services to deploy and monitor instead of one, but each can scale independently and a slow LLM call can't starve API request threads |
| **PostgreSQL + `pgvector`** over a dedicated vector database | One database serves transactional data, RLS, full-text search, and vector search | Pinecone, Weaviate, Qdrant, FAISS | Less advanced ANN tuning than a dedicated vector store offers, in exchange for one fewer stateful system and transactional consistency between metadata and vectors |
| **LangGraph** for the investigation agent | An explicit state machine (nodes/edges/interrupts) is auditable and resumable in a way an unconstrained agent loop is not | A single long LLM tool-calling loop (e.g. a plain ReAct agent) | More upfront design work to define nodes and edges, in exchange for deterministic, testable control flow and a real human-in-the-loop primitive |
| **LiteLLM gateway** instead of a hard-coded provider SDK (ADR-005) | Model/provider choice becomes a config change, not a code change; `langchain-anthropic` was deliberately never wired in as an alternate call path | Direct Anthropic or OpenAI SDK calls; a LangChain `ChatModel` adapter | An extra abstraction layer, in exchange for not being locked to one provider — confirmed during a cleanup pass that removed the never-used `langchain-anthropic` dependency entirely |
| **Weighted-*linear*, not weighted-logistic, risk combiner** | A linear combination lets an auditor see exactly what changed when a signal's contribution shifts; a logistic model would obscure that | A logistic regression combiner, a learned meta-model | Less statistically expressive than a learned combiner, in exchange for interpretability — explicitly the stated reason in the code itself |
| **Deterministic vendor-name normalization**, not fuzzy matching | Predictable, auditable resolution — the same input always produces the same vendor grouping | Fuzzy/edit-distance matching (e.g. Levenshtein-based) | Misses near-duplicate spellings normalization doesn't cover (e.g. "Acme Incorporated" vs. "Acme Inc"), in exchange for zero false-merge risk |
| **RLS enforced by Postgres**, not application-layer filtering | An application bug (a missing `WHERE engagement_id = ...`) cannot leak cross-engagement data if the database itself won't return the rows | Application-layer tenant filtering only | Requires `current_setting('app.current_user_id')` to be set correctly on every connection — a real operational discipline, but the failure mode (no rows) is safe, not silent leakage |
| **Paragraph-based chunking**, not fixed-token windows | Audit documents (policies, contracts, memos) have meaningful paragraph structure; splitting mid-paragraph produces worse evidence citations | Fixed-size token windows with overlap | More code than a naive fixed-window splitter, in exchange for citations that land on complete thoughts |
| **No chain-of-thought or few-shot prompting** in any agent node | The graph's node decomposition *is* the reasoning structure — a wrong intermediate step is visible and correctable at a node boundary, unlike inside one model's internal reasoning | A single ReAct-style prompt with in-context exemplars | More nodes and edges to design and test, in exchange for a debuggable, interruptible reasoning process |
| **Mandatory human sign-off on every finding** | The product's entire premise is that AI can draft but not adjudicate | Auto-publishing high-confidence AI findings | Slower time-to-report than a fully automated pipeline, in exchange for defensible, human-accountable output |
| **Next.js BFF pattern** | Keeps bearer tokens server-side; the browser never holds a credential that could be exfiltrated via XSS | A pure SPA calling `apps/api` directly with a client-held token | An extra network hop (browser → BFF → API) for every request |
| **No cloud IaC yet** | Local Docker Compose was sufficient to prove the architecture; committing to a cloud target (Azure Container Apps, AKS, ECS) before it's needed would be premature | Building Bicep/Terraform alongside every feature | The project cannot yet be deployed outside a single Docker host — a real, acknowledged limitation, not a hidden one |

---

## 18. Challenges & Solutions

- **Keeping the AI honest about what it's actually built.** Early on, an LLM asked "what can you
  do?" will describe designed-but-unbuilt features as if they exist. **Solution:** Ray's
  direct-answer path is grounded in `ray_reference.py`, a hand-authored, continuously updated
  description of the platform's *actual* current capabilities — not its design documents.
- **Engagement isolation must survive an application bug.** Filtering by `engagement_id` in
  application code is one missed `WHERE` clause away from a cross-tenant data leak. **Solution:**
  push isolation into Postgres Row-Level Security, so the database itself refuses to return rows
  outside the caller's engagements regardless of what the query above it forgot to add.
- **Chunking that doesn't break citations.** A fixed-token sliding window regularly cuts a
  sentence or clause in half, which makes an evidence citation misleading. **Solution:**
  paragraph-first chunking with a word-count ceiling, only splitting oversized paragraphs, with
  overlap applied solely to the split case.
- **Validating an ML ensemble with no labeled ground truth.** The demo dataset has no
  independently confirmed fraud labels to score the Isolation Forest / HDBSCAN signals against.
  **Solution, stated honestly rather than hidden:** use the rule engine's own flagged anomalies as
  a proxy label, measure agreement (not real-world accuracy) via cross-validation and ablation,
  and say so explicitly in the model-validation output and in this document — a synthetic ROC-AUC
  number with an undisclosed caveat would be actively misleading in an audit tool.
  `risk.anomalies.status` already accumulates investigator-confirmed true/false-positive
  dispositions as the right long-run label source, once enough reviewed volume exists.
- **Two independently deployed services sharing a database without sharing code.** The temptation
  is to import a shared ORM model or utility package across `apps/api` and
  `services/agent-orchestrator`. **Solution:** the two services never share a Python package;
  cross-service reads are raw parameterized SQL against a schema both are allowed to see — a
  deliberate constraint to keep the services independently deployable.
- **Human-in-the-loop that actually pauses.** A resumable interrupt needs the graph's state to
  survive between the pause and the human's decision. **Solution:** a durable Postgres
  checkpointer (`AsyncPostgresSaver`, `agent_checkpoints` schema) — a run paused for review
  survives a process restart. In-memory is only a loud fallback if Postgres is unreachable at
  startup (see [Section 3](#3-system-architecture)).

---

## 19. Future Enhancements

In rough priority order:

> **Recently shipped (no longer future):** Azure Bicep IaC + CD workflow; Key Vault secret store;
> Redis rate limiting; `pip-audit`/`npm audit` in CI + Dependabot; Tesseract OCR; persisted usage
> ledger with budget guard; Testing Library component tests; durable agent checkpoints (`AsyncPostgresSaver`,
> `agent_checkpoints` schema); fused hybrid search (`GET /search/hybrid`, reciprocal rank
> fusion, k=60 — the default in the UI, the BFF, and the agent's retrieval tool); async
> embedding jobs per document (`POST .../embeddings/jobs` → 202, pollable, with per-document
> history). What remains of the old embedding item is only the multi-document queue below.

1. **Per-engagement combiner reweighting.** The ML ensemble's `0.40/0.30/0.15/0.15` weights are
   fixed constants; a real reweighting UI/API needs a place to persist an engagement's chosen
   weights and is deferred until that storage exists.
2. **Investigator-confirmed fraud labels.** `risk.anomalies.status`'s disposition field is the
   right long-run source of true labels for retraining/re-validating the ML ensemble against real
   outcomes instead of the rule engine's own proxy labels — deferred until enough reviewed volume
   accumulates.
3. **Multi-document embedding queue.** Embedding jobs exist per document (one background job per
   document, no queue); a queue across documents with retries/backoff is still deferred.
4. **Prove the Azure deployment end to end.** Bicep + CD exist (see *Recently shipped* below) but
   have not been run against a live subscription from this repo; a first real deploy, a smoke
   test, and a rollback drill are the remaining work. Also: a formal security review.
5. **Browser end-to-end tests.** Vitest unit and component (Testing Library) tests exist (192 tests);
   there are no Playwright-style end-to-end tests against the running stack.
8. **A live `sql` evidence specialist.** The graph node and its prompt already exist
   ("select a parameterized query template and bind its parameters, never author raw SQL") but no
   backing endpoint executes such a template yet.
9. **Budget alerting.** The usage ledger is persisted (`agent.llm_usage`) with a budget guard and
   a usage endpoint; proactive alerts to a human when a budget nears its limit are not built.
10. **Prompt/eval write UI.** The prompt-version (create/promote/rollback) and eval-run
    endpoints exist, and BFF routes proxy them, but the web pages are read-only for those —
    there is no UI to create a prompt version, promote/roll one back, or start an eval run.
11. **Neo4j tenancy.** Vendor-graph isolation is application-enforced, not RLS (Neo4j has no
    RLS); cross-engagement leakage is a code concern, tested in integration tests.
12. **OCR quality tuning.** OCR exists (Tesseract); per-language models and layout-aware table extraction do not.
13. **Multi-agent / GraphRAG exploration** for cross-document reasoning that goes beyond
    single-hop vendor entity resolution.

---

## 20. Contributing

The contribution standard for this repository:

- **Branch naming:** `type/short-description` (`feat/`, `fix/`, `refactor/`, `docs/`, `chore/`, `ci/`)
- **Commits:** Conventional Commits, scoped to the bounded context touched, with a body explaining *why*
- **Every change** must pass `ruff`, `import-linter`, `mypy --strict`, and the unit test suite
  before review — enforced in CI, not left to reviewer discretion
- **No cross-context or cross-layer imports** — `domain` never imports `infrastructure` or
  `interface`; one bounded context never reaches into another's internals
- **No placeholder code** — a function either does what it claims or doesn't exist yet; no
  `TODO: implement` stubs merged to `main`

---

## 21. License

**No `LICENSE` file is currently present in this repository.** In the absence of one, the default
under copyright law is **all rights reserved** — treat this codebase as proprietary unless and
until a LICENSE file is added. If open-sourcing is intended, adding an explicit license (e.g. MIT,
Apache-2.0) is a straightforward next step; this document does not assume one on the maintainer's
behalf.

---

## 22. Acknowledgements

AuditMind AI is built on the shoulders of the following open-source projects:
**FastAPI**, **SQLAlchemy**, **Alembic**, **Pydantic**, **asyncpg**, **python-jose**,
**structlog** (backend); **Next.js**, **React**, **TanStack Query**, **Tailwind CSS**,
**lucide-react** (frontend); **LangGraph**, **LangChain-core**, **LiteLLM** (agent runtime);
**scikit-learn**, **HDBSCAN**, **sentence-transformers** and the **BAAI/bge-m3** embedding model,
**PostgreSQL** and **pgvector**, **Neo4j** (data and ML); **fpdf2** (PDF export);
**OpenTelemetry**, **Prometheus**, **Grafana** (observability); **Ruff**, **mypy**,
**import-linter**, **pytest** (tooling). Special credit to **Benford's Law** and the forensic-
accounting literature (Nigrini) underpinning the leading-digit anomaly test in
[Section 9](#9-fraud-detection--the-ml-risk-ensemble). Authentication is built against
**Microsoft Entra ID**'s OIDC/JWKS standard.

</div>

---

<div align="center">
  <img src="https://capsule-render.vercel.app/api?type=waving&color=gradient&customColorList=6,11,20&height=150&section=footer&animation=fadeIn" width="100%"/>
</div>

### `apps/api` — PBC Client Portal with AI Prescreen (Wave 3)

> Built, not yet live. Structured evidence requests, magic-link client
> access (no login, no account, free client seats), upload with an AI
> prescreen on arrival, per-request comments, reminder scheduling, live
> completeness, roll-forward templates, and accepted uploads feeding the RAG
> corpus are implemented and tested — but no live upload has ever run
> against a real engagement, the prescreen currently runs its deterministic
> heuristic (no LLM gateway is configured, and every result says
> `llm_used: false`), no mail service is wired for reminders or inbound
> email, and the migration has not yet run on live Postgres. Until those
> run, the setup endpoint honestly reports them as not configured. Full
> architecture, wiring steps and live proof list:
> [`docs/pbc-portal-wave3.md`](docs/pbc-portal-wave3.md).

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/engagements/{engagement_id}/pbc/setup` | Setup checklist (inbound email, prescreen mode, ingestion, mail) |
| `GET` / `POST` | `/v1/engagements/{engagement_id}/pbc/requests` | List / create evidence requests |
| `GET` | `/v1/engagements/{engagement_id}/pbc/requests/{request_id}` | One request (with `effective_status`) |
| `POST` | `.../requests/{request_id}/waive` | Waive (not after receipt) |
| `GET` | `/v1/engagements/{engagement_id}/pbc/completeness` | Live completeness (received / outstanding / overdue / waived) |
| `POST` | `.../requests/{request_id}/upload` | Multipart upload + prescreen on arrival |
| `GET` | `.../requests/{request_id}/uploads` | Versions (`?include_superseded=true`) |
| `GET` | `/v1/engagements/{engagement_id}/pbc/prescreens/review-queue` | Human review queue |
| `POST` | `.../prescreens/{prescreen_id}/accept` | Human accept → ingest into RAG corpus, request received |
| `POST` | `.../prescreens/{prescreen_id}/reject` | Human reject (reason recorded) |
| `GET` / `POST` | `.../requests/{request_id}/comments` | Comment thread |
| `GET` / `POST` | `/v1/engagements/{engagement_id}/pbc/templates` | List / save a period as a template |
| `POST` | `.../templates/{template_id}/roll-forward` | Copy a template into a new period as drafts |
| `GET` / `POST` | `/v1/engagements/{engagement_id}/pbc/magic-links` | List / create (token returned once, hash stored only) |
| `POST` | `.../magic-links/{link_id}/revoke` | Revoke |
| `GET` | `/v1/engagements/{engagement_id}/pbc/reminders` | Scheduled reminders |
| `POST` | `.../requests/{request_id}/reminders` | Schedule a reminder |
| `POST` | `/v1/engagements/{engagement_id}/pbc/reminders/run-due` | Run due reminders (never marked sent without mail) |
| `GET` | `/v1/pbc/portal/{token}/requests` | The client's own items only (magic link, no login) |
| `GET` | `/v1/pbc/portal/{token}/completeness` | The client's completeness |
| `GET` / `POST` | `/v1/pbc/portal/{token}/requests/{request_id}/comments` | Client comment thread |
| `GET` | `/v1/pbc/portal/{token}/requests/{request_id}/uploads` | All versions of the client's uploads |
| `POST` | `/v1/pbc/portal/{token}/requests/{request_id}/upload` | Client multipart upload + prescreen |
| `POST` | `/v1/pbc/inbound-email` | Public, HMAC-verified email-forward hook (401 on a bad signature) |

A client sees only the requests assigned to their own email — enforced in
the service, the routes, and the database (RLS policy on the magic-link
token hash). A prescreen below the 0.70 confidence threshold, or with any
verdict other than a confident match, is never auto-accepted. File versions
are preserved: v2 replaces v1 as current, v1 stays retrievable.

### `apps/api` — Trust Pack (Wave 4: SOC 2, model cards, eval reports)

> Built, not yet live. The SOC 2 readiness checklist (18 controls mapped
> to CC6/CC7/CC8, Processing Integrity and Confidentiality, with the Type II
> observation clock honestly at "not started" — 3–12 months, cannot be
> compressed), per-model cards generated from registry + eval data (INDEX
> pricing labelled), published quarterly eval reports from real standing
> runs, the sub-processor list with residency statements, the Privacy Act
> automated-decision disclosure (APP 1.7–1.9, effective 10 Dec 2026) and
> the ISA 240 / ASA 240 reliance note (effective for periods beginning
> on/after 15 Dec 2026) are implemented and tested — but the migration has
> not yet run on live Postgres, no eval report has been published from a
> live standing run, and no SOC 2 report exists to fulfil a request with
> (fulfilment is refused while none does). The Trust Centre (`/trust-centre`)
> shows all of it. Full architecture, honesty rules and live proof list:
> [`docs/trust-pack-wave4.md`](docs/trust-pack-wave4.md).

| Method | Path | Description |
|---|---|---|
| `GET` | `/v1/trust/soc2-checklist` | Checklist + Type II clock |
| `PATCH` | `/v1/trust/soc2-checklist/{control_id}` | Admin-only status change |
| `GET` | `/v1/trust/sub-processors` | Sub-processors + isolation statement |
| `GET` | `/v1/trust/model-cards` | Generated cards, INDEX pricing labelled |
| `GET` | `/v1/trust/disclosures/automated-decisions` | Privacy Act APP 1.7–1.9 disclosure |
| `GET` | `/v1/trust/disclosures/reliance-note` | ISA 240 / ASA 240 reliance note |
| `GET` / `POST` | `/v1/trust/report-requests` | Admin list / record a request (201) |
| `PATCH` | `/v1/trust/report-requests/{request_id}` | Admin status change (fulfilment refused) |
| `GET` / `POST` | `/v1/engagements/{id}/trust/eval-reports` | List / publish (201) |
| `GET` | `/v1/engagements/{id}/trust/eval-reports/{report_id}` | One published report |
| `GET` | `/v1/engagements/{id}/trust/disclosure` | Per-engagement disclosure |

An eval report publishes only measured numbers: with no champion-mode
standing runs the publish call refuses rather than publishing an empty
report, and a model with no measured eval run reports no scores on its
card. A revised ISA 500 is never cited as current — it does not exist yet.
