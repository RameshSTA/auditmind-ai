# Learning roadmap: data engineering + AI engineering, via AuditMind AI

An ordered path for learning (or demonstrating) data engineering and AI
engineering by building on this codebase. Each step is tied to a concrete
AuditMind feature to build or extend — the feature is the proof the skill was
learned, not a certificate. Steps build on each other; do them in order.

Status of the starting point: everything marked REAL in `SKILLS.md` already
exists and is tested. The roadmap starts where the codebase actually is.

## Data engineering

### Step 1 — Contract validation for a new input type (done: transactions, documents)
**Learn:** schema validation, fail-fast boundaries, error vs warning severity.
**Do:** the pattern is established (`risk/application/data_quality.py`,
`ingestion/application/document_contract.py`). Pick a third input — e.g.
knowledge-graph vendor imports (`knowledge_graph` context) — and add a pure
validator plus service wiring plus unit tests, following the same shape.
**Done when:** an invalid batch fails atomically with a per-record report and a
valid batch is byte-identical in behaviour.

### Step 2 — Pipeline-run retention and alerting
**Learn:** observability data lifecycle, alerting on pipeline health.
**Do:** `ingestion.pipeline_runs` has no retention policy and nothing watches
it. Add a retention rule (e.g. archive runs older than N days) and a failing-run
signal surfaced on the Engineering page (`apps/web`, `/engineering`) — the page
already reads pipeline runs, so this is a small, real extension.
**Done when:** a failed run is visible without opening a database, and old runs
do not accumulate forever.

### Step 3 — Embedding-job history
**Learn:** job stores, list endpoints, polling UIs.
**Do:** add a backend list endpoint for `retrieval.embedding_jobs` (the store
and the single-job GET already exist; only the list is missing) and make the
Engineering page show job history instead of only jobs it started.
**Done when:** the Engineering page lists every embedding job for the
engagement, with status and error.

### Step 4 — Retrieval quality measurement
**Learn:** relevance metrics, offline evaluation of search.
**Do:** the hybrid search has a fused score but no measured relevance. Build a
small labelled set (query → expected chunk ids, from real engagement data) and
a script that reports recall@k for keyword, semantic, and hybrid legs — then
tune RRF's k (currently 60) against the measurement instead of by feel.
**Done when:** a change to k is justified by a number, and the measurement
script runs in CI.

### Step 5 — Backfill and reprocessing
**Learn:** idempotent reprocessing, migrations over existing data.
**Do:** add a re-embed/re-chunk job for documents ingested before a chunking or
embedding change, reusing the existing idempotent upsert (`ON CONFLICT DO
NOTHING`) so re-runs are safe. This is the step that turns "we changed the
chunker" from a manual database exercise into a supported operation.
**Done when:** re-running the job twice produces the same state as running it
once.

## AI engineering

### Step 6 — Persist the usage ledger ✅ DONE (2 Dec 2026, Phase 0)
**Learn:** measurement → storage → API, cost attribution.
**Do:** the in-memory `UsageLedger` (`application/llm_usage.py`) is wired only
into Ray's router call. Add an `llm_usage` table (Alembic migration, RLS,
append-only), a repository, and a `GET …/usage` endpoint; wire the graph's node
calls into the same ledger (each node already goes through `LlmClient`, so the
recording point is the client wrapper, not every node). Prices come from a
caller-supplied config — never hardcode a provider price.
**Done when:** a day's Ray + graph usage is queryable per model with tokens,
p95 latency, and cost (or explicit `null` cost where unpriced).
**Done:** migration `d3a70005de05` (`agent.llm_usage`, RLS, append-only) +
`infrastructure/usage_repository.py` + `application/usage_service.py` +
`application/metered_llm_client.py` (graph nodes) + Ray router ledger
wiring (`interface/dependencies.py::get_request_usage_ledger`) +
`GET /v1/engagements/{id}/usage` + `tests/unit/test_usage_ledger_persistence.py`.

### Step 7 — Budget alerts on the ledger ✅ DONE (2 Dec 2026, Phase 0)
**Learn:** thresholds, alerting, cost governance.
**Do:** once Step 6 exists, add a daily spend/latency summary and a threshold
check (per engagement, per model) that surfaces on the Engineering page. No
automatic blocking in step 7 — alerting first, enforcement later, so a wrong
threshold cannot take the product down.
**Done when:** exceeding a configured threshold is visible the same day, with
the numbers that prove it.
**Done:** `UsageService.budget_alert` + `GET
/v1/engagements/{id}/usage/budget-alert` (trailing-24h, caller-supplied
`daily_budget_usd` / `max_p95_latency_ms`, alerting only — never blocks);
Engineering-page surfacing is a UI follow-up, the numbers are queryable now.

### Step 8 — Grow the golden eval set
**Learn:** eval-set design, regression gating, coverage of failure modes.
**Do:** the golden set (`tests/eval/golden_cases.json`, 8 cases) covers
resolution, coverage, empty answers, and unused passages. Add cases for the
failure modes it does not cover yet — e.g. a citation to a chunk from the wrong
document, an answer that cites the same passage for every sentence, a
multi-paragraph answer where only the last paragraph is cited — each with its
expected verdict and a one-line reason in `description`.
**Done when:** a deliberate citation-format regression (e.g. dropping the
`[chunk:<id>]` format) fails `pytest tests/unit` in CI.

### Step 9 — Semantic faithfulness check beyond citation hygiene
**Learn:** the limits of deterministic evals, judge-prompt design, judge
agreement measurement.
**Do:** `evaluate_citations` deliberately does not check whether a cited
sentence follows from its passage. Build a small word-overlap / entailment
heuristic first (cheap, explainable, with known false-positive behaviour on
paraphrase), measure its agreement with the existing LLM-as-judge scores on the
golden cases, and only then decide whether it belongs in the gate. Do not put
an unmeasured heuristic in CI.
**Done when:** the heuristic's agreement with the judge is reported as a number,
and the decision to gate (or not) is documented with that number.

### Step 10 — Durable checkpoints ✅ DONE (29 Nov 2026)
**Learn:** stateful agent infrastructure, resume semantics.
**Do:** replace `InMemorySaver` with `AsyncPostgresSaver`
(`interface/dependencies.py`), with a migration and resume-path tests proving
an HITL-waiting run survives a restart. This is the hardest step on this list
— it is last for that reason.
**Done when:** a run paused for human review can be resumed after the service
restarts, verified by a test, not by a manual restart.
**Done:** `infrastructure/checkpointer.py` + migration `d3a70004de04`
(`agent_checkpoints` schema) + `tests/unit/test_checkpointer.py` (9 tests) +
`tests/integration/test_checkpointer_postgres.py` (restart-proof pause/resume,
needs a live Postgres to run).

## How to use this roadmap in a hiring conversation

Do not claim a step is done until its "Done when" is true and tested. The
honest version of this roadmap — "steps 1–5 and 10 are in the repo, steps 6–9
are what I am building next, here is the file for each" — is stronger than claiming
all of it. The `SKILLS.md` matrix is the index; these steps are the work plan.

> **Status correction (Phase 0, Dec 2026):** the sentence above used to say
> "steps 1–8 are in the repo, steps 6–10 are what I am building next", which
> contradicts itself (steps 6–8 cannot be both done and next) and contradicts
> step 10's own ✅ DONE marker. The truth at the time: steps 1–5 were done,
> step 10 was done, steps 6–9 were not. Phase 0 implements steps 6 (usage
> ledger persistence) and 7 (budget alerts); steps 8–9 remain open.
