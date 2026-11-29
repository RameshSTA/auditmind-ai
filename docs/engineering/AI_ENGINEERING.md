# AI engineering in AuditMind AI

How AI engineering is actually applied in this codebase — the model layer, the
agent, the guardrails, and the evals, with the files that implement each part.

## 1. Model access: one gateway, by alias

Every model call goes through LiteLLM, configured declaratively in
`services/agent-orchestrator/config/litellm.yaml`:

- `primary-model` → `openai/gpt-4o` (default, `AGENT_DEFAULT_MODEL`)
- `fast-model` → `openai/gpt-4o-mini` (lightweight, high-volume calls)
- Retries 3, 60s timeout per call, circuit breaker after 3 consecutive failures.

No domain service imports a provider SDK. The only thing agent code calls is
the `LlmClient` port (`domain/ports.py`: one method, `complete(messages,
model, max_tokens) -> ModelResponse`), and `ModelResponse` carries the text,
the model alias, and coarse token counts. Switching provider or model is a
config edit — the alias names stay stable for every caller. The provider
credential comes from `AGENT_LLM_API_KEY` and is never written to the config.

## 2. The agent: a LangGraph state machine, not a single prompt

`application/graph.py` + `application/nodes.py` + `application/orchestrator.py`
— a 9-role / 11-node graph (planner, specialists, evaluation, guardrails) with
an explicit state object, retries, and checkpoints. The graph is the right shape
for "gather evidence, draft a finding, get sign-off"; chat turns that need one
decision go through the lighter `CopilotChatService` instead
(`application/copilot_chat_service.py`), which makes exactly one router LLM call
and then answers, invokes one direct action, or hands off to the full graph.

**Checkpoints are durable:** `AsyncPostgresSaver` (`infrastructure/checkpointer.py`,
`agent_checkpoints` schema, migration `d3a70004de04`) — a run paused at the HITL
interrupt survives a restart and resumes from a new process. If Postgres is
unreachable at startup the service falls back to the shared `InMemorySaver` with a
loud warning (and `get_checkpointer_backend()` reports which backend is live), so the
service still boots — HITL durability is what is lost. The old dead
`agent.checkpoints` table was dropped by the same migration; the checkpointer owns
its own tables and no application code ever wrote to that table.

## 3. Prompt versioning

Prompts are data, not string literals scattered through the code:

- `agent.prompt_versions` table (migration `d3a70003de03`): role, version,
  content, model alias, status draft/active/archived. A partial unique index
  enforces one active version per role; promoting archives the previous active
  one. Versions are global-by-role (no `engagement_id`).
- `application/prompt_service.py` + routes `POST /v1/prompts`,
  `GET /v1/prompts`, `POST /v1/prompts/{id}/promote|rollback`.
- `AgentNodes` takes an optional `prompt_resolver`; every LLM node resolves
  `get_active(role)` with fallback to the exact hardcoded string — behaviour is
  unchanged when no versions exist (verified by a test asserting byte-identical
  fallback prompts). `get_active` never writes on read.

## 4. RAG: retrieval grounds the draft, citations prove it

- Specialists gather evidence through tools in `application/tool_registry.py`
  (notably `hybrid_search`, which calls apps/api's fused search) **before**
  any drafting. The LLM only ever sees what retrieval returned.
- Drafts cite evidence as `[chunk:<id>]` markers, where `<id>` is a real chunk
  primary key in apps/api's `ingestion` schema — checkable against an actual
  row, not a model-invented reference.
- Findings are written back as drafts (`submit_finding_draft`) and only count
  once a human signs off through apps/api's existing gate.

## 5. Guardrails: deterministic, before the model

`application/nodes.py` scanners, exposed as a service in
`application/guardrail_service.py` (`POST /v1/guardrails/test` reuses the exact
scanner regexes — no duplicated pattern lists):

- **Prompt injection**: 19 deterministic patterns (ignore/disregard/reveal/
  override/bypass/developer-mode/jailbreak phrasings). A hit is a hard block
  before any LLM call.
- **PII**: email, AU-mobile / international phone, Luhn-valid card-shaped digit
  runs, SSN-shaped tokens. Hits are `soft` — they force mandatory HITL review
  and are redacted before forwarding, not silently dropped.
- The scan is a deterministic pattern check, not a classifier: PII outside
  these shapes is not caught, and the code says so.

**Wiring that matters:** `CopilotChatService` previously forwarded raw input
straight to the router LLM (the graph's `guardrail_in` only protects runs
started via `start_run`). It now scans first: an injection hit persists the
turn (marked `guardrail: injection_blocked`), returns a safe refusal, and never
calls the LLM, any action, or an investigation; PII is redacted before
forwarding and the redaction is noted in message metadata.

## 6. Evaluation: three layers, each honest about its scope

| Layer | What it checks | What it does not check | Where |
|---|---|---|---|
| Citation hygiene (deterministic) | Every `[chunk:<id>]` resolves to a supplied passage; at least half the answer's sentences carry a citation (default 0.5) | Whether a cited sentence actually follows from its passage | `application/retrieval_eval.py` (`evaluate_citations`) |
| Golden eval set (regression gate) | 8 fixed cases with known verdicts, run in the unit suite so a citation-hygiene regression fails CI | Anything semantic; anything not in the 8 cases | `tests/eval/golden_cases.json`, `application/golden_eval.py`, `tests/unit/test_golden_eval.py` |
| LLM-as-judge (semantic) | A second model call scores a draft's groundedness, parsed deterministically | — (it is the semantic check; it costs a model call and can itself be wrong) | `application/nodes.py` evaluation node, `application/evaluation.py` |

Eval runs are persisted (`agent.eval_runs`, same migration as prompt
versions): `POST /v1/engagements/{id}/evals/run` (201) runs
`evaluate_citations` per case; the judge step is optional — with no LLM
configured it records `judge_available: false, judge_score: null` instead of
failing the run. `GET …/evals/runs` lists them.

`passed` from the citation checker means "citation hygiene is sound", not
"every claim is true". The docs and the code both say that; conflating the two
is the most common eval mistake in RAG systems.

## 7. LLM usage / cost-latency ledger

`application/llm_usage.py` — pure accounting, no model call, no persistence:

- `LlmUsageRecord`: model alias, prompt/completion tokens, `latency_ms`,
  timestamp. Negative tokens or latency raise.
- `UsageLedger`: per-model totals, total tokens, mean/p95 latency (nearest
  rank), call count.
- **Cost is computed only from caller-supplied per-1M-token prices.** No
  provider price is baked in — published prices change, and an invented price
  would turn the ledger into fiction. With no price, cost is `None` (unknown),
  never 0.0. `total_cost_usd` returns `None` unless *every* recorded model has
  a price, so a partial total never silently understates spend.
- Wired minimally into `CopilotChatService` via an optional `usage_ledger`
  parameter (default `None`): each router LLM call is timed and recorded with
  the token counts from `ModelResponse`. Recording never changes routing,
  prompts, or the reply, and a ledger failure never fails the chat turn.
  Injection-blocked turns record nothing — the LLM was never called.

**Status: DEMO, not REAL.** The ledger is in-memory and only covers Copilot's
router call (not the graph's node calls). There is no `llm_usage` table, no
endpoint, and no budget alert. Those are the next steps (see
`LEARNING_ROADMAP.md`).

## 8. Observability

Trace IDs on every request, OpenTelemetry traces/metrics via OTLP
(`apps/api/src/auditmind_api/shared/telemetry.py`, `shared/metrics.py`),
Grafana dashboards under `infra/docker/grafana/`. What is missing at the AI
layer specifically: per-model-call latency/cost is now *measured* (the ledger)
but not yet *exported* to the dashboards — that is the persistence step above.

## What is not here yet (honest gaps)

- Usage-ledger persistence, API, and budget alerts.
- Prompt create/promote/rollback UI and eval-run creation UI (BFF routes
  exist; the Engineering page is read-only for those).
- Parameterised-SQL endpoint for the SQL specialist (graph node/tool only).
- Rate limiting / secrets manager; cloud IaC / image push.
