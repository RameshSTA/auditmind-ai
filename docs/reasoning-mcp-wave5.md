# Wave 5 — Claude-style transparent reasoning + MCP tool layer

**Status:** implemented, unit-tested, not yet proven live. Docker is not
installed in the build environment, so no live migration, live LLM call,
live Neo4j, or `make dev` run has happened — the exact live proof still
needed on a machine with Docker is listed at the end.

## What this wave adds

1. **Transparent reasoning** (agent service) — per-step thinking budgets
   (`low` 1024 / `medium` 4096 / `high` 16384 / `max` 65536 tokens, plus a
   100k per-run cap), summarised reasoning traces stored with each
   finding (considered, ruled out + why, confidence, what would change
   the conclusion — never raw chain-of-thought verbatim), automatic
   effort escalation on low confidence (< 0.5 escalates, < 0.3
   abstains), and summarise-and-continue compaction for long runs
   (logged as a compaction event; the durable step trace is never
   dropped). Review UI: "How did Ray reason about this?" on every
   finding card.
2. **Specialist subagents** — explorer (`audit-cheap`), reviewer
   (`audit-primary`, read-only, challenges findings), adjudicator
   (`audit-escalation`, only for high-risk findings / disagreements).
   Each runs in its own context and returns a summary + verdict to the
   orchestrator; routing goes through the Wave 1 router aliases, never
   a hardcoded vendor model. An unparseable verdict is an abstention,
   never assumed agreement.
3. **Skills** — versioned procedure packs (`journal-entry-testing`,
   `revenue-recognition`, `vendor-payments`, v1 active, seeded) with
   steps, checks, and expected evidence; versioned in the DB with the
   prompt-registry pattern (draft → promote → active, one active per
   name); a run records which skill version was invoked.
4. **Deterministic hooks** — blocking, non-LLM guardrails (PII scan,
   citation check, no-posting rule, constitution check) that run in
   `guardrail_out` before any LLM output is used and before any write.
   A hook failure blocks the action (severity `violation` halts the
   graph) and is logged. PII details list hit *kinds* only, never
   values.
5. **MCP tool layer** (apps/api `mcp` context) — MCP servers for
   `ledger`, `documents`, `knowledge-graph` (read-only first; the two
   write-flavoured tools are approval-gated: `propose_finding_draft`
   creates a *draft* through the existing human sign-off, and
   `request_write_approval` records a pending request and never
   executes the write), plus an MCP client gateway for external servers
   (client's SharePoint/Drive) with an allow-list and full audit
   logging of every call. The wire protocol is real MCP: JSON-RPC 2.0
   dispatch using the MCP Python SDK's own types (`mcp.types.Tool`,
   `TextContent`, `CallToolResult`), protocol versions `2025-03-26`
   and `2025-06-18`, and the SDK's Streamable HTTP client for the
   gateway. Server-initiated SSE streams are not supported in v1
   (GET on the RPC endpoint is 405, documented).
6. **Audit Constitution** — seven principles, enforced in the system
   prompt (prepended to every agent system prompt), the judge
   (citation check + evaluation), deterministic hooks, and human
   sign-off; versioned like prompts; seeded as active v1 by migration
   `e4a70001de01`; published to buyers at `GET /v1/trust/constitution`
   (single source of truth: `agent.constitution_versions`).
7. **Frontend** — `ReasoningTracePanel` (finding cards),
   `SubagentActivityPanel` (Monitoring → agent runs),
   `SkillsLibraryPanel` (new Skills tab), `McpPanel` (new MCP Tools
   tab), `ConstitutionPanel` (Trust Centre). All reads go through the
   BFF; no browser call touches a backend directly.

## Key files

| Area | Where |
| --- | --- |
| Reasoning / subagents / skills / hooks / constitution (agent) | `services/agent-orchestrator/src/agent_orchestrator/domain/{reasoning,constitution,skills}.py`, `application/{reasoning_service,subagents,skills_service,hooks,constitution}.py`, `interface/{schemas,dependencies}.py`, `main.py` |
| MCP servers / gateway / dispatcher (API) | `apps/api/src/auditmind_api/mcp/{domain,application,infrastructure,interface}/`, `apps/api/src/auditmind_api/composition/mcp_bridges.py` |
| Constitution publication (API) | `apps/api/src/auditmind_api/trust/{domain/ports,domain/entities,infrastructure/constitution_lookup,application/services,interface/}` |
| Migrations | `apps/api/migrations/versions/f7a70001ce01_mcp_servers_allowlist_call_log.py`, `services/agent-orchestrator/migrations/versions/e3a70001de01_*.py` + `e4a70001de01_seed_audit_constitution.py` |
| Frontend | `apps/web/src/components/{ReasoningTracePanel,SubagentActivityPanel,SkillsLibraryPanel,McpPanel,ConstitutionPanel}.tsx`, `apps/web/src/app/api/bff/{skills,trust/constitution,mcp,...}` |

## Dependency notes

* `mcp>=1.0,<2.0` + `sse-starlette>=2.0,<3.0` (apps/api). The SDK
  pulls starlette 1.x, which conflicts with FastAPI 0.115's
  starlette <0.47 pin — sse-starlette 2.x is the compatible line
  (verified: `pip check` clean). Only the SDK's *types* and *client*
  are used directly; the server transport is a FastAPI route so
  authN/authZ stay on FastAPI dependencies.
* The agent venv had `mcp` installed during development; it is not
  needed there (no agent code imports it) and was removed at the end
  of the wave — see the cleanup note in the final report.

## Honest limits (v1)

* No live 5-minute feed / live LLM / live Neo4j proof yet (see below).
* MCP gateway: external auth is a per-call bearer token, never stored;
  SharePoint/Drive OAuth (app registrations in the client's own
  tenant) is a documented follow-up, not wired.
* Graph reads are Postgres-backed (the kg context's own fallback data);
  Neo4j is not a dependency of the MCP layer in v1.
* The constitution's `enforced_by` checklist is duplicated (with a
  pointer comment) between the agent service and the trust lookup,
  because the trust context may not import the agent service's code.

## Live proof still needed (on a machine with Docker)

1. `make migrate` + `make agent-migrate` (migrations `f7a70001ce01`,
   `e3a70001de01`, `e4a70001de01`), then `make dev`.
2. Integration tests (`make test`, `make agent-test`) — they need live
   Postgres; unit tests are the green gate that ran here.
3. One live LLM investigation end-to-end: reasoning trace stored with
   a finding, subagent activity on a run, a skill invoked, a hook
   blocking an uncited draft, and the constitution visible in the
   Trust Centre.
4. One live MCP round-trip: `tools/call` on `ledger` via the JSON-RPC
   endpoint, and one external-server call through the gateway.
5. Verify the seeded constitution v1 row is active and the Trust
   Centre shows it.
