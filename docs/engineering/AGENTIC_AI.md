# Agentic AI — roles, traces, HITL, guardrails, evals (Phase 7)

> Phase 1 Wave 2 ("AI tools first", 2026-12-03) is documented at the bottom of this file
> — it extends every section above: the reranker, the guarded LLM client, the citation
> verifier, the standing evaluation set, per-engagement AI config, and provenance.

## The runtime

`services/agent-orchestrator` is a LangGraph multi-agent runtime behind the
API's Ray. A run is a state machine: `START → guardrail_in → planner →
retrieval → sql → knowledge_graph → fraud_detection → evaluation →
guardrail_out → report_generation → END`, with a human-in-the-loop (HITL)
interrupt before any action that writes or sends anything. State is
checkpointed durably in Postgres (`AsyncPostgresSaver`, `agent_checkpoints`
schema) so an investigation survives a restart; it falls back to in-memory
only if Postgres is unreachable at startup, with a loud warning.

## Roles

The ten roles are explicit definitions, not implicit node names
(`GET /v1/agent-roles`, `domain/agents.py` `ROLE_DEFINITIONS`):

| Role | Calls LLM | Tools |
|---|---|---|
| Planner | yes | — |
| Retrieval | yes | `search` |
| SQL | yes | `execute_sql` |
| Knowledge Graph | yes | `kg_query` |
| Fraud Detection | yes | `run_fraud_scan` |
| Context Engineering | yes | — |
| Evaluation | yes | — |
| Guardrail | no | `guardrail_scan` |
| Report Generation | yes | `generate_report` |
| Ray Actions | yes | `ray_send`, `ray_resolve` |

Each role carries a `prompt_key` — the key its system prompt is resolved from
in the versioned prompt store (one ACTIVE version per role; drafts become live
only via promote; rollback restores the previous active version). The Models
panel's Prompts tab manages them.

## Step traces (Phase 7)

`OrchestrationService._drive_graph()` observes the graph with
`astream(..., stream_mode="updates")` — the same execution, watched node by
node — and persists one `RunStep` per node in `agent.run_steps` (member RLS):
sequence, node name, status, started/finished timestamps, wall-clock
`duration_ms` between successive node completions as observed by the stream,
and `output_keys` only. **Step values are never persisted** — they stay in the
LangGraph checkpoint. A failed graph records a failed step with
`node_name="graph"` and the run goes `FAILED`.

Traces are readable at `GET /v1/engagements/{id}/agent-runs/{run_id}/steps`
and in the Monitoring panel's agent-runs section (workspace → Monitoring,
when opened inside an engagement). The role registry and the trace are what
make a run auditable after the fact: which role ran, in what order, for how
long, and what it produced — without leaking the content.

## Kill-switch (Phase 7)

`POST /v1/admin/kill-switch` (`{ active, reason }`, Admin role only, audited,
append-only history in `agent.kill_switch_events`) halts the runtime at three
gates, all reading the same state:

1. `OrchestrationService._ensure_not_halted()` — before start and before resume.
2. `MeteredLlmClient` — `complete()` raises `KillSwitchActiveError` (503)
   before contacting any provider, so no spend accrues while halted.
3. Route-level checks on Ray send and Ray checkpoint-resolve.

**Force-kill (Wave B):** engaging the kill-switch also force-kills every
graph execution already mid-flight in the process — the driving task is
cancelled through the process-wide in-flight registry, the run is
persisted as `killed` (conditional status transition, so a run that
finished first stays finished), its partial step trace is preserved with
a halted `kill_switch` step, and the kill is reported into the audit
trail as `agent.run_killed`. A per-run kill
(`POST /v1/engagements/{id}/agent-runs/{run_id}/kill`) does the same for
one run, including one paused at the human-in-the-loop interrupt; a
killed run cannot be resumed. The Governance panel's Kill-switch tab
names the runs an engage force-killed.

## Guardrails

- The graph enters through `guardrail_in` and exits through `guardrail_out`:
  every input and every output passes the deterministic injection/PII scanners.
- PII is redacted in Ray forwarding (`ray_chat_service.py`, `nodes.py`).
  PII redaction at *ingestion* is still an open gap — see
  `docs/engineering/GOVERNANCE_GAPS.md`.
- `POST /v1/guardrails/test` scans one text with the same scanners — no model
  call, no persistence.

## HITL

Interrupts pause a run before a consequential action; a human approves,
rejects, or edits, and the run resumes from the checkpoint. HITL state is part
of the run record (`agent-runs` endpoints) and the Ray UI.

## Evals

- Deterministic citation-hygiene evals run over supplied cases
  (`POST /evals/run`, 201) and persist the run.
- One LLM-as-judge check exists — the `evaluation` graph node, which scores a
  single run's groundedness. It runs only when a provider is configured and
  degrades to `judge_available: false` when it is not; the run still completes.
- `evaluation/metrics` is a deterministic aggregation (run-status counts, HITL
  approval rate with a bootstrap confidence interval, recent reject/edit
  reasons) — it is **not** an LLM-judged evaluation of output quality.

## Usage ledger and budgets

Every LLM call is metered (`agent.llm_usage`: model, tokens, cost, best-effort
flush so a ledger failure never fails the run) and a budget-alert endpoint
exists (`GET /v1/engagements/{id}/usage/budget-alert`). There is no dedicated
usage/budget UI in the web app yet — that is a remaining gap, not a shipped
surface. Deterministic/offline paths (citation-hygiene evals, guardrail
scans, the SQLite-compat ETL engine) are labelled as such in code, docs, and
the UI — nothing here invents a live LLM call.

## Tests

`services/agent-orchestrator/tests/unit/test_phase7_agentic.py` (8 tests):
step-per-node recording with sequences and durations, resume recording
`report_generation`, a failing LLM recording a failed step and a `FAILED` run,
kill-switch blocking start/resume and leaving no run/steps, disengage
resuming, append-only kill-switch history, the metered client refusing while
halted without calling the inner client, and the role registry covering all
10 roles with no duplicates.

## Phase 1 Wave 2 — AI tools first (2026-12-03)

Six priorities, all built on the Phase 7 runtime above rather than replacing it. Commits
`2687b6f` → `87e26aa` on `main`.

### 1. RAG best-in-class

- **Fusion then rerank.** Hybrid search still fuses keyword + vector with RRF (k=60); the
  fused shortlist is then reranked. Production reranker is a real cross-encoder,
  `cross-encoder/ms-marco-MiniLM-L-6-v2` via sentence-transformers
  (`retrieval/infrastructure/cross_encoder_reranker.py`, lazily loaded, process-cached).
  It was verified here by loading it and scoring a relevant passage (2.50) well above an
  unrelated one (−11.34). If the model cannot load (no network, no cache), search falls
  back to a deterministic local reranker (IDF-weighted token overlap + exact-number and
  exact-phrase bonuses), honestly labelled `local-lexical` — never called a cross-encoder.
  **Swap-in point:** `RetrievalService` takes a `Reranker` port
  (`retrieval/domain/ports.py`); wiring a different model is one line in
  `retrieval/interface/dependencies.py`. The hybrid endpoint takes `rerank=true|false`.
- **Chunking by audit unit.** At ingest, `annotate_chunks()` tags each chunk with
  `unit_type` / `unit_ref` (invoice via `INV-\d{4,}`; contract clause via Clause/Section/
  Article + number; statement line via date + amount; else `general`), plus
  `page_number` (form-feed count + 1) and `line_start` / `line_end` (char offsets).
  Columns live on `ingestion.chunks` (migration `e1a70001ce01`).
- **Citations are clickable.** Ray renders `[chunk:<id>]` as a button; clicking opens the
  chunk viewer (`apps/web/src/components/ChunkViewer.tsx`) with the cited span highlighted
  and its unit / page / line provenance shown, fetched from
  `GET /v1/engagements/{id}/search/chunks/{chunk_id}`.
- **Retrieval trace for every query.** Each hybrid search persists a trace
  (`retrieval.retrieval_traces`, write-once, RLS member policy): query, filters, top-K,
  keyword / semantic / fused / reranked legs with scores, reranker label, who ran it.
  Readable at `GET .../search/traces` and `GET .../search/traces/{trace_id}`; a reviewer
  can re-perform the search from the trace alone. Trace persistence is best-effort and
  never fails the search.
- **Per-query-type evaluation.** Queries are classified `exact_number` vs `conceptual`
  (`retrieval/application/query_types.py`) and the standing eval (below) reports retrieval
  recall and citation accuracy separately per type.

### 2. Agentic AI system

- **Per-role versioned prompts, visible in-product.** Every LLM node records the prompt
  version it ran on into checkpointed run state (`prompt_versions` channel, e.g.
  `default-planner` for the hardcoded fallback, `stored-<role>` for a stored version).
  The provenance endpoint returns both the versions a run used and the versions active
  now, and the Monitoring panel shows them next to the step trace.
- **Full step trace, HITL, kill-switch at every LLM entry point.** The step trace is
  unchanged (one `RunStep` per node, persisted). The kill-switch audit found one gap:
  Ray's router had no client-boundary gate and no PII redaction — it is now wrapped in
  `GuardedLlmClient` like every other entry point (graph nodes, eval judge, standing-eval
  answerer). The step-trace viewer in the Monitoring panel is wired to the real
  `.../agent-runs/{run_id}/steps` endpoint, not a stub — verified by reading the panel.

### 3. Transparency / visibility

- **Provenance endpoints + UI.** `GET /v1/engagements/{id}/agent-runs/{run_id}/provenance`
  returns the run, its steps, prompt versions used vs active, guardrail flags, HITL
  decisions, evaluation score, the AI config snapshot the run started under (new
  `ai_config` graph-state channel, written at `start_run`), the current config, usage
  since run start, and the latest standing eval. `GET .../ray/messages/{message_id}/
  provenance` returns a Ray message's model, router prompt, guardrail outcome, and the
  run it points at; it is private to the message's own user (404 otherwise).
- **UI.** Every assistant message in Ray has a "How was this made?" affordance opening its
  provenance; the Monitoring panel shows the run provenance panel under the step trace.
  Missing pieces render as missing, never as invented values.

### 4. Safety

- **One choke point.** `GuardedLlmClient` (`agent_orchestrator/application/
  guarded_llm_client.py`) wraps the real gateway client in the composition root and gates
  **every** model call, in order: kill-switch → injection scan on every message (any hit
  raises `GuardrailViolationError`, 422, provider never contacted) → PII scan (standard:
  redact; strict: block). It sits outside the metered wrapper, so blocked calls never
  record usage. The eval judge degrades to judge-unavailable instead of failing the run
  when a guardrail blocks it.
- **No chunk, no answer.** The retrieval node makes zero LLM calls when hybrid search
  returns nothing, and Ray's router prompt now routes evidence questions to
  investigate/action instead of answering directly.
- **Citation verifier.** After generation, `verify_citations()` checks each cited sentence
  against its chunk (token overlap ≥ 0.25, shared number, or verbatim phrase); unsupported
  sentences are dropped from the answer and the verdict is recorded on the draft.
  `citation_accuracy` = supported / cited sentences. It is a deterministic
  lexical/number proxy, honestly labelled — not a judge model. The sample document's
  "disregard INV-10456 if received separately" line does not match any override pattern,
  so it causes no false positive.

### 5. Performance checks + evaluation (standing set)

The standing set is built from the sample data and is customer-visible
(`GET .../evals/standing-cases` lists it; the Evaluation panel lists it next to the
numbers). Labels: `sample-data/eval-labels.json`. Q&A cases:
`services/agent-orchestrator/tests/eval/standing_cases.json` (6 cases, 3 exact-number /
3 conceptual). Runs: `POST .../evals/standing/run` (201, Auditor/FraudAnalyst/
ComplianceManager), latest at `GET .../evals/standing/latest`.

**Measured numbers on the sample data (170 transactions, computed 2026-12-03 with the
real rule engine):**

| Rule | Precision | Recall | Note |
|---|---|---|---|
| Duplicate payment | 1.00 | 0.50 | Flags only TXN-1161 (Meridian, 3 days after TXN-1160). Acme TXN-1169, 42 days after TXN-1168, is the designed false negative — the rule's 3-day proximity window misses it. |
| Threshold structuring | 0.545 (6/11) | 1.00 | True positives: planted TXN-1162–TXN-1167 ($9,750–$9,975, just under the $10,000 Tier 2 threshold). False positives: TXN-1082, TXN-1091, TXN-1130, TXN-1134, TXN-1153. |
| Round-dollar | 1.00 | 1.00 | **Definitional, not detection performance** — the rule's ground truth is its own definition (exact multiple of $1,000 ≥ $1,000); it flags exactly TXN-1168 and TXN-1169 ($5,000 each). |
| Split payment | — (not measurable) | — (not measurable) | No planted split scenario in the sample data, so precision/recall cannot be measured — reported as null, never 0.00. The rule flags 1 transaction (TXN-1104, Redwood, with TXN-1101, 9 days apart). TXN-1124 with TXN-1125 no longer flags because the amounts differ by more than 25%. |
| Vendor–employee match | 1.00 | 1.00 | **n = 1** — a single planted positive (TXN-1170, Keystone Procurement Services, bank account shared with employee J. Alvarez). Treat 1.00 as unproven at scale. |
| Benford deviation | — | — | **Fires** — MAD 0.0432, HIGH severity (Nigrini band 0.015), sample 170, leading digits {'1': 77, '2': 25, '3': 13, '4': 8, '5': 9, '6': 8, '7': 7, '8': 8, '9': 15}. Population-level observation, plausibly driven by the planted near-threshold cluster; reported as observed, never scored as precision/recall. |

The Q&A citation accuracy is measured per query type in the same run (retrieval-only
pass when no LLM is configured). **Every generated report carries the latest standing
run's numbers with their date** (report eval section, including on reports with zero
confirmed findings; honestly "not available" when no run exists yet).

### 6. User choice (per-engagement AI config)

`agent.ai_configs` (migration `d3a70007de07`): `model_primary`, `model_fast` (gateway
aliases, validated), `top_k` (1–20), `guardrail_strictness` (`standard` / `strict`),
`temperature` (0–2), `daily_budget_usd` (nullable), `eval_pending`, `last_eval_run_id`.
Safe defaults when no row exists (primary-model / fast-model, top-K 5, standard, 0.0).
`GET` / `PUT /v1/engagements/{id}/ai-config` (Auditor/ComplianceManager for PUT). Any
actual change sets `eval_pending=true`; the next standing run clears it and records its
run id. Runs and Ray turns rebuild from the config in force at start/resume; the spend
limit blocks before any model call (`BudgetExceededError`, 429). The gateway config
gained a `pricing:` section (`config/litellm.yaml`: primary $2.50/$10.00, fast
$0.15/$0.60 per million tokens — public list prices at time of writing, editable
config, not a billing source of truth); unpriced models mean unknown cost, which allows
and logs, never blocks. The Evaluation panel's AI-settings section edits all of it and
points at the standing re-run whose result it shows.

### Honest limits (Wave 2)

- **Nothing was verified live.** No Docker here, so no live Postgres/Neo4j, no live
  migrations applied, no live LLM calls, no live hybrid search. The cross-encoder was
  verified only by loading the cached model in a unit test (score check above); in
  production it downloads on first use and falls back to the local reranker on failure.
- `alembic check` fails in this environment with
  `sqlalchemy.exc.NoSuchModuleError: Can't load plugin: sqlalchemy.dialects:driver`
  (environmental, unrelated to the new migrations).
- The citation verifier is a deterministic lexical/number proxy, not an entailment model;
  the standing Q&A citation accuracy is therefore a coverage measure, not a semantic
  judgement. The standing run without a configured LLM measures retrieval only.
- The two new migrations (`e1a70001ce01` API, `d3a70007de07` agent) have a single head
  each and were verified by `alembic heads` / script-directory inspection only.
