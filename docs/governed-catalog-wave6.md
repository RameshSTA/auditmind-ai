# AuditMind AI — Wave 6: Databricks-Style Governed Evidence + Model Catalog

Wave 6 implements the research report's Rankings #6 (Databricks bar, §B2) at
Postgres cost: a governed evidence catalog in Postgres, an immutable versioned
evidence store with time travel, a unified model/prompt registry with
promotion gates, LiteLLM as the catalog-backed AI gateway, scheduled
job history, and "Ask the engagement" (Genie pattern, with audit discipline).
Databricks itself was **not** adopted — wrong scale and price for a 2–10-person
firm (small-team estimates $1,800–2,500/mo); only the governance patterns were
copied. Everything below is verified by unit tests; the live proof that still
needs a machine with Docker is listed at the end.

## 1. Governed evidence catalog (Unity Catalog pattern, Postgres-sized)

`catalog.assets` (migration `f8a70001ce01`) holds one row per governed asset:
document, table, model, prompt, finding, report, skill, eval run, job run,
ask answer. Each asset has a name, an owner, `read_roles` / `write_roles`
(engagement-role lists; empty `read_roles` means every engagement member may
read), and `source_table` / `source_id` linking it to the row it governs —
the catalog layers governance on top of real rows, it never copies them.
`catalog.asset_lineage` holds parent → child edges (source → chunk →
retrieval → finding → report), append-only.

- Browse/search: `GET /v1/engagements/{id}/catalog/governed/assets`
  (`asset_type`, `owner`, `search`). Assets the caller's role may not read are
  omitted, not leaked as stubs.
- Register: `POST …/governed/assets` (author role). Version 1 is written at
  the same time, so an asset is versioned from birth.
- Curate: `PATCH …/governed/assets/{asset_id}` — owner / description /
  permissions. Every update writes a new immutable version.
- Lineage: `POST …/governed/assets/{asset_id}/lineage` (child = the URL asset),
  `GET …/lineage` returns ancestors, descendants and edges. A self-edge is
  refused; both assets must be readable and the child writable by the caller.

All writes are audit-logged (`catalog.asset_registered`,
`catalog.asset_updated`, `catalog.asset_lineage_added`).

## 2. Immutable versioned evidence store with time travel

`catalog.asset_versions` is append-only (SELECT/INSERT grants only, no
UPDATE/DELETE). Each version carries a JSON snapshot, a content hash, and a
per-asset SHA-256 hash chain (`prev_hash` → `entry_hash`, genesis `"0" * 64`,
same construction as the audit trail's chain — see
`catalog/domain/versioning.py`). History is never mutated: a correction is a
new version whose `supersedes_version_id` points at the version it replaces.

- `POST …/assets/{id}/versions` — record a correction.
- `GET …/assets/{id}/versions` — the full version list, oldest first.
- `GET …/assets/{id}/versions/verify` — recomputes the chain from the stored
  versions; `chain_intact` comes from recomputation, never from a stored flag.
- `GET …/assets/{id}/as-of?at=…` — the version effective at a timestamp.
- `GET …/governed/time-travel?at=…` — "what did we know on 30 June?": every
  asset with the version effective then, plus counts by type and a
  chain-intact verdict, reconstructed from versions + the hash chain only.
  A future date is refused.

## 3. Unified model/prompt registry with promotion gates

`GET …/governed/registry/models` unifies the Wave 1 LLM registry
(`agent.llm_model_versions`) and the fraud ensemble (`risk.model_versions`,
with eval evidence from the latest `risk.experiments` metrics recorded
against the version) in one list. Each entry carries its Champion/Challenger
role, status, traffic share, eval history (eval-run count, latest eval
scores), rollback target, residency, and its promotion gate:

- LLM gate (Wave 1 thresholds): citation precision ≥ 0.80, citation recall ≥
  0.80, abstention ≥ 0.80 (only checked when the eval set contained canary
  questions), cost/task ≤ $1.00, latency p95 ≤ 60 s. A missing metric is a
  failed check ("no measurement"), never a skipped one.
- Ensemble gate: model-validation precision/recall ≥ 0.80; with no recorded
  experiment metrics it fails closed.

The catalog **shows** the gate; promotion itself stays with the owning
registry (agent registry service, risk registry) — the catalog never promotes.
`POST …/governed/registry/sync` imports the owning registries into the
catalog as governed `model` / `prompt` assets (idempotent — re-running it
registers only versions added since the last sync).
`GET …/governed/registry/prompts` lists every prompt version with its model
alias.

## 4. LiteLLM as the AI gateway, catalog-backed

Gateway visibility reads `agent.llm_usage` — the rows the Wave 1 gateway
already writes per call:

- `GET …/governed/gateway/events` (`model_alias`, `user_id`, `limit`) — which
  model served which request, token counts, latency, cost, and whether a
  fallback served it.
- `GET …/governed/gateway/spend` — trailing-24h spend per model alias, with
  the priced/unpriced split. A null cost means the model is unpriced:
  unknown, never free. The hard budget cap is enforced by the Wave 1 gateway
  in the agent service (per-engagement AI config); it is not stored in the
  API database, so the catalog reports `daily_budget_usd: null` and says so
  rather than inventing a cap.

## 5. Scheduled sync / monitoring / eval jobs

`catalog.scheduled_jobs` records job definitions (kind: `ingestion` /
`xero_sync` / `monitoring` / `eval`; a 5-field cron schedule; enabled flag)
and `catalog.job_runs` records executions (attempt, status, duration, error,
`alert_sent`). Retries are new rows with a higher attempt number. No new
scheduler service was introduced — the catalog records schedules and runs
for the existing Wave 2 machinery.

- `POST …/governed/jobs`, `PATCH …/governed/jobs/{id}` (enable/disable),
  `POST …/governed/job-runs` (record one execution).
- `GET …/governed/jobs/runs` — one run history across the machinery:
  catalog job runs plus the Wave 2 Xero sync runs (`xero_sync.sync_runs`)
  and monitoring runs (`xero_sync.monitoring_runs`), newest first, each row
  labelled with its source.

## 6. "Ask the engagement" (Genie pattern, with audit discipline)

`POST …/governed/ask` routes a plain-language question to one governed
template by keyword overlap (`catalog/domain/ask_templates.py`: findings,
documents, anomalies, transactions by source, top risk transactions). The
template's fixed, code-reviewed `SELECT` computes the numbers; the answer
returns the SQL, the rows, and the citations — and a verbalisation that is a
fixed template sentence over those rows, through the `audit-primary` alias.
With no live LLM configured the answer says the verbalisation is a fixed
template, never claiming model words it did not get. A question that matches
no template is not routed. Every routed answer is recorded as a governed
`ask_answer` asset and audit-logged (`catalog.ask_answered`).

## Frontend

Catalog → Governed catalog tab (`GovernedCatalogPanel`): Assets (browse /
search / filter, per-asset lineage + versions + hash-chain verification,
time-travel date picker), Registry (unified models with gate verdicts,
prompts, sync button), Gateway (spend + events), Jobs (create / enable /
disable, run history), Ask (question box, SQL + rows + citations shown).
BFF routes live under
`src/app/api/bff/engagements/[engagementId]/catalog/governed/…`.

## What was NOT built (honest limits)

- No live Postgres run here (Docker is not installed): the migration has not
  been applied, RLS policies have not been executed, and no endpoint has
  been exercised against a real database. Unit tests use in-memory fakes.
- No live LLM call: "Ask the engagement" verbalisation is deterministic;
  the `audit-primary` alias names the model that would verbalise when a live
  gateway call is available.
- The ensemble promotion gate has no measured precision/recall until a
  model-validation experiment is recorded against a version in
  `risk.experiments`.
- The daily budget cap is visible as "enforced by the gateway, not stored
  here" — the catalog does not yet read the agent service's per-engagement
  AI config.

## Live proof still needed (on the user's Mac)

1. `make dev`, then `make migrate` (applies `f8a70001ce01`) — confirm the five
   tables and RLS policies exist.
2. Register an asset, update it, verify the hash chain via the UI, and
   time-travel to a date between the two versions — v1 must come back.
3. `POST …/registry/sync`, then check the Registry tab shows the LLM models,
   the ensemble, and the prompts with gate verdicts.
4. Run one gateway call and one scheduled job, then check the Gateway and
   Jobs tabs show them.
5. Ask "How many findings are confirmed?" in the Ask tab — SQL, rows and
   citations must be shown.
