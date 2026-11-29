# Engineering skills in AuditMind AI

How the data-engineering and AI-engineering work in this codebase maps to the
skills a recruiter (or a hiring manager) actually asks about. Every row names the
exact file or endpoint that demonstrates it — no skill is claimed without one.

Status key: **REAL** — implemented, tested, and wired into the running product.
**DEMO** — implemented and tested, but only exercised through fakes, a local
script, or a read-only UI (no live production traffic yet). **ROADMAP** — not
built; the doc names what is missing so the gap is honest, not hidden.

## Data engineering

| Skill | In one sentence | Why a recruiter cares | Where it lives in AuditMind | Status |
|---|---|---|---|---|
| Schema / contract validation | Reject bad input at the boundary with a structured report instead of crashing halfway through a write. | Bad data that enters silently is the most expensive kind — it corrupts every downstream report and model. | `apps/api/src/auditmind_api/risk/application/data_quality.py` (`check_transaction_records`, per-record errors/warnings); `apps/api/src/auditmind_api/ingestion/application/document_contract.py` (`validate_document_text`, empty/oversized/chunk-count checks) wired into `IngestionService.ingest_document` | REAL |
| Pipeline observability | Every ingestion attempt leaves an auditable run record with stage, counts, and error. | When a pipeline breaks at 2am, the run record is what tells you where — "no run record" means guessing. | `ingestion.pipeline_runs` table + `IngestionService` recorder; `GET /v1/engagements/{id}/pipeline-runs` | REAL |
| Data-quality reporting | Quality checks are persisted as reports, not just raised as errors, so failed imports stay auditable. | Auditors need evidence that bad data was caught, not just that it was rejected. | `risk.data_quality_reports` table; `GET /v1/engagements/{id}/data-quality-reports` | REAL |
| Data lineage | Any document can be traced to the exact chunks it produced, in order, with character offsets. | Lineage is how you answer "where did this finding's evidence come from?" | `GET /v1/engagements/{id}/documents/{document_id}/lineage` | REAL |
| Idempotent ingestion | Re-uploading the same file returns the original document instead of duplicating rows. | Duplicate rows are a correctness bug and a storage cost; idempotency is the standard fix. | `IngestionService.ingest_document` (SHA-256 dedupe before parse/store) | REAL |
| Async / background jobs | Long work (embedding generation) returns 202 immediately and runs after the response. | Synchronous embedding on the request path times out on large documents and blocks the user. | `POST …/documents/{id}/embeddings/jobs` → 202, `retrieval.embedding_jobs` table, FastAPI `BackgroundTasks` | REAL |
| Hybrid search / ranking fusion | Keyword and vector results are fused with reciprocal-rank fusion (RRF, k=60) instead of returning two unrelated lists. | Either leg alone misses results; fusion is the standard way to combine them without hand-tuned weights. | `apps/api/src/auditmind_api/retrieval/application/hybrid.py`; `GET …/search/hybrid` | REAL |
| Vector embeddings | Documents are embedded with BGE-M3 into `vector(1024)` columns for semantic search. | Semantic search is what makes "find the clause about duplicate payments" work when the words differ. | `apps/api/src/auditmind_api/retrieval/infrastructure/bge_m3_embedding_generator.py` | REAL |
| ML feature / signal engineering | Raw transactions become scored signals (rules, Isolation Forest, HDBSCAN cohort, graph centrality) combined with fixed, documented weights. | Models are only as good as their features; the ensemble weights are the auditable decision. | `apps/api/src/auditmind_api/risk/application/combiner.py` (weights 0.40/0.30/0.15/0.15), `features.py`, `ml_signals.py` | REAL |
| Model validation | The ensemble is validated in-app (drift/quality checks) rather than assumed correct after training. | An unvalidated model silently degrades; validation is what keeps a risk score trustworthy. | `apps/api/src/auditmind_api/risk/application/model_validation.py` | REAL |
| Multi-tenancy / row-level security | Every table is engagement-scoped by Postgres RLS, not just by application code. | Application-only tenancy leaks on the first missed `WHERE` clause; RLS enforces it in the database. | Migrations under `apps/api/migrations/` (RLS + `FORCE RLS` policies) | REAL |
| Schema migrations | Every schema change is a versioned Alembic migration with a single linear head. | Unversioned schema changes are how staging and production drift apart. | `apps/api/migrations/`, `services/agent-orchestrator/migrations/` | REAL |

## AI engineering

| Skill | In one sentence | Why a recruiter cares | Where it lives in AuditMind | Status |
|---|---|---|---|---|
| LLM gateway / model routing | All model calls go through one LiteLLM gateway by alias (`primary-model` → GPT-4o, `fast-model` → GPT-4o-mini); swapping a model is a config edit, not a code change. | Provider lock-in and scattered API keys are the two most common LLM-architecture mistakes. | `services/agent-orchestrator/config/litellm.yaml`; `LlmClient` port in `domain/ports.py` | REAL |
| Prompt versioning | Prompts are versioned rows with exactly one active version per role; promoting archives the previous one, and nodes fall back to the hardcoded prompt when none exists. | Changing a prompt without versioning is an unreviewable production change. | `agent.prompt_versions` table; `application/prompt_service.py`; `POST /v1/prompts/{id}/promote` | REAL |
| Guardrails (prompt injection + PII) | Deterministic scanners block injection attempts before any LLM call and redact PII before forwarding, with the block/redaction persisted in the chat record. | An agent that forwards raw user input to a model is a prompt-injection incident waiting to happen. | `application/nodes.py` scanners; `application/guardrail_service.py`; `POST /v1/guardrails/test`; wired into `CopilotChatService` | REAL |
| Retrieval-augmented generation (RAG) | Agent drafts are grounded in passages retrieved by hybrid search, and every claim carries a checkable `[chunk:<id>]` citation. | Uncited LLM output in an audit product is unusable — evidence is the product. | `application/tool_registry.py` (`hybrid_search` tool); `application/nodes.py` (retrieval node) | REAL |
| Citation evaluation | A deterministic checker verifies every citation resolves to a supplied passage and that at least half the answer's sentences are cited. | "The model cited something" is worthless unless the citation actually exists. | `application/retrieval_eval.py` (`evaluate_citations`); `POST /v1/engagements/{id}/evals/run` | REAL |
| Golden eval set (regression gate) | A fixed set of 8 hand-written cases with known verdicts runs in the unit suite, so a future retrieval/citation change that breaks citation hygiene fails CI. | Eval scores that only run manually regress silently; a gate in CI is what makes evals real. | `tests/eval/golden_cases.json`; `application/golden_eval.py`; `tests/unit/test_golden_eval.py` | REAL |
| LLM-as-judge evaluation | A second model call scores a draft's groundedness, parsed deterministically, as the semantic check the citation checker deliberately does not do. | Deterministic checks catch format; only a judge (or a human) catches a cited sentence that misstates its passage. | `application/nodes.py` evaluation node; `application/evaluation.py` | REAL |
| LLM usage / cost-latency ledger | Every Copilot router call is recorded (model alias, tokens, latency); cost is computed only from caller-supplied per-1M-token prices, never invented ones. | You cannot manage LLM spend or latency you do not measure — and invented prices are worse than no prices. | `application/llm_usage.py` (`UsageLedger`); wired into `CopilotChatService` via an optional `usage_ledger` parameter | DEMO |
| Human-in-the-loop (HITL) | Draft findings pause for a human decision before anything is published, with the decision recorded. | In audit, an agent that publishes without sign-off is a liability, not a feature. | `application/graph.py` (interrupt); `application/orchestrator.py` (`resume_after_review`) | REAL |
| Agent orchestration (LangGraph) | A 9-role / 11-node state graph (planner, specialists, evaluation, guardrails) runs investigations end to end. | Multi-step agent work needs explicit state, retries, and checkpoints — not a single prompt. | `application/graph.py`, `application/nodes.py`, `application/orchestrator.py` | REAL |
| Observability (traces + metrics) | Requests carry trace IDs and emit OpenTelemetry traces/metrics to a collector (Grafana dashboards in `infra/`). | "The agent was slow yesterday" is undebuggable without traces per run and per model call. | `apps/api/src/auditmind_api/shared/telemetry.py`, `shared/metrics.py`; `infra/docker/grafana/` | REAL |
| Eval-run persistence | Eval runs are persisted per engagement (pass rate, mean coverage, judge availability) and listed via API. | Evals that are not recorded cannot be trended, so quality drift goes unnoticed. | `agent.eval_runs` table; `GET /v1/engagements/{id}/evals/runs` | REAL |

## Still roadmap (not claimed above)

- **Usage-ledger persistence + API**: the ledger is in-memory and only wired
  into Copilot's router call; there is no `llm_usage` table, no endpoint, and no
  budget alert yet.
- **Durable agent checkpoints**: `AsyncPostgresSaver` in its own
  `agent_checkpoints` schema (migration `d3a70004de04`); a restart no longer drops
  HITL-waiting runs. Falls back to `InMemorySaver` with a warning only if Postgres
  is unreachable at startup.
- **Rate limiting / secrets manager**: no limiter and no secrets manager yet.
- **Parameterised-SQL endpoint for the SQL specialist**: the specialist exists
  as a graph node/tool, with no live `apps/api` endpoint executing a SQL template.
- **Cloud IaC / image push**: no infrastructure-as-code or registry push yet.
- **Neo4j tenancy**: application-enforced, not RLS (Neo4j has no RLS equivalent).
