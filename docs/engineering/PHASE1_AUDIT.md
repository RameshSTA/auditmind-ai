# Phase 1 — Final Audit Wave (2026-12-03)

Component-by-component functional audit of AuditMind AI after Wave 3, then
fixes for every gap found. All checks below are unit/integration-style checks
against the real service code (no stubs); Docker is not installed on this
machine, so `make dev`, live migrations, live LLM calls and live Neo4j were
**not** run here — see "Live proof still missing" for the exact Mac commands
that prove each item live.

## Verdicts

| Component | What was tested | Verdict | What was fixed |
|---|---|---|---|
| Ingestion / OCR | PDF text extraction + OCR fallback (`parsers.py`, `ocr.py` via pytesseract, loud named failure when tesseract is missing); CSV/Excel import; Xero/MYOB connectors wired in the ingestion router | PASS | — |
| Hybrid search + Ray (backend) | Ray router prompt ("no chunk, no answer" for evidence questions), input guardrails, kill-switch check in `send_ray_message`, usage ledger, message persistence, provenance endpoint | PASS | PII scan gaps (see below) |
| Ray (frontend) | `WorkspaceShell` Ray toggle + resizable pane + page context on `/engagements/[id]` and `/workspace/*` only; the 8 legacy section pages had only a sidebar link to standalone `/ray` (no context) and a palette `toggle-ray` action nothing listened to | **FAIL → FIXED** | AppChrome top-bar Ray button + slide-over `RayPanel` on all 8 legacy pages, section as `pageContext`; AppChrome now listens for `auditmind:toggle-ray`; Escape/backdrop/route-change close |
| Rule engine | Wave 3 measured precision/recall on the 170-transaction sample (see `PHASE1_WAVE3.md`); rule catalog endpoints wired to the Risk panel | PASS | — |
| ML ensemble | Wave 3 explanations + disposition feedback loop (see `PHASE1_WAVE3.md`); serving-endpoint and model-version routes exist and are called by ModelsPanel | PASS | Experiment log-metric route was dead from the UI — now wired (see below) |
| Knowledge graph | Resolution, vendor list/network, graph tests, lineage; vendor attributes came from transaction payloads, not Neo4j node properties | **FAIL → FIXED** | Vendor nodes now carry `bank_account_last4`, `created_by`, `approved_by`, `created_date` (first-seen wins); `run_graph_tests` prefers node values; vendor-360 panel shows them. Full bank account deliberately stays out of Neo4j (PII) — test (a) still matches it from the payload |
| Notebooks / SQL editor | Full notebook + cell CRUD and `POST /notebooks/cells/{id}/run` (`run_cell` → `_execute_cell` runs real SQL) | PASS | — |
| ETL pipelines | `execute_pipeline`: real local Spark (`pyspark-local`) when pyspark is installed, `sqlite-compat` fallback otherwise, honestly labelled; SELECT-only | PASS | — |
| Model registry | Registry + serving + experiments routes called by ModelsPanel; experiment creation/completion wired | PASS | Log-metric form added for running runs |
| Experiments | List/detail/create/complete wired; `POST .../experiments/{runId}/metrics` existed with no caller | **FAIL → FIXED** | Log-metric form in the run detail (running runs only; backend merges, rejects completed runs) |
| Dashboards | Gold-mart BFF routes return real data; shared-dashboard page fetches the real API endpoint server-side (`/v1/dashboards/shared/{token}`) | PASS | — |
| Governance / audit trail | Hash chain + verify + retention setting + agent-run bridge (below); GovernancePanel shows the truncation count | **FAIL → FIXED** | Agent `run_completed` bridge; retention enforcement CLI |
| Reports | Unsigned findings block generation (`unsigned-findings-block-report`, lists the unsigned findings); eval numbers in reports (Wave 3) | PASS | — |
| Continuous monitoring | MonitoringPanel calls `/api/bff/system/health`, which live-checks `/healthz` + `/readyz` on both services | PASS | — |
| Eval harness | Standing eval + per-engagement AI config + eval runs wired in EvaluationPanel; traces persisted | PASS | Retrieval traces were dead from the UI — now wired (see below) |
| PBC portal | **No such named feature exists** in code or docs (grep for `pbc`, `portal` is empty). The client-facing surface is the public shared-dashboard page (`/shared/dashboards/[token]`), audited above | NAMING GAP | Documented, not invented |
| Proof metrics | **No such named feature exists.** The closest surfaces are the EvaluationPanel + standing eval + reports eval section, audited above | NAMING GAP | Documented, not invented |

## Fixes in this wave (commits, all by Ramesh Shrestha, none pushed)

1. `632267c` — Agent `run_completed` bridge into the API audit trail: `POST
   /v1/engagements/{id}/audit-events/agent-run` (fixed action
   `agent.run_completed`, actor `agent`, non-terminal statuses rejected 422);
   orchestrator records terminal runs best-effort (a bridge failure never fails
   the run). 7 new tests.
2. `39746f8` + `bb1afc1` + `de8542e` — Checksum-gated bare TFN + Medicare PII
   coverage: TFN weights [1,4,3,7,5,8,6,9,10] mod 11; Medicare 10/11-digit
   and grouped forms with the [1,3,7,9,1,3,7,9] check; ABN explicitly
   untouched. Residual trade-off (documented in `AU_HOSTING.md`): ~1-in-11
   random 9-digit runs pass the TFN checksum by chance. `de8542e` fixed the
   one test the full suite caught that the earlier subset run missed: the old
   test used `123456782` as its "never a TFN" example — the same number the
   new gate correctly flags.
3. `1b0bb21` — Retention enforcement: `scripts/retention_enforce.py` (real
   entry point; `--dry-run` default, `--apply` deletes, `--export-dir`
   archives deleted rows as JSONL) + `AuditTrailService.enforce_retention`
   and a maintenance-only repository port (the app port stays append-only).
   Runs under a dedicated maintenance role (DELETE grant + BYPASSRLS — the
   script refuses to run without it, so a misconfigured credential fails
   loudly instead of silently seeing zero rows). Each run writes a
   hash-chained `audit.retention_truncated` marker naming the deleted head
   hash; `verify_chain` accepts a link into a marker-named hash as an
   authorised restart (counted as `retention_truncated`) while an unmarked
   gap still reports broken. GovernancePanel shows the count. 6 new tests.
4. `8d3cd82` — Vendor master-data attributes on the Neo4j Vendor node (see
   table). 2 new tests.
5. `5f0c439` — Ray top-bar button + slide-over on the legacy section pages
   (see table). 5 new tests; vitest now compiles JSX with the automatic
   runtime, matching Next.
6. `9069f5f` — Wired three dead BFF routes: experiment log-metric form
   (ModelsPanel), data-quality-reports list + issue detail (PipelinesPanel),
   retrieval-traces list + per-trace legs (EvidencePanel). 4 new tests (the
   two lists; the detail views and the metric form need a row click to open,
   so they are verified by inspection against the BFF route and backend
   schema — there is no jsdom/testing-library in this repo to click with).

## BFF routes deliberately left API-only (not wired to a panel)

These exist as real backend endpoints + BFF routes but have no browser
caller, and wiring each would add UI surface nobody asked for:

- `documents/{id}/lineage`, `documents/{id}/embeddings` POST (sync — the
  panel deliberately uses async embedding jobs), `documents/{id}/embedding-jobs/{jobId}`
- `etl/lineage`, `etl/pipelines/{pipelineId}`, `etl/runs/{runId}`, `pipeline-runs/{runId}`
  (events are streamed via SSE instead)
- `prompts/{promptId}`, `agent-runs/{runId}` (list/steps/provenance are called),
  `risk/serving-endpoints/{endpointId}`, `bff/session` (no caller found anywhere)

## Also verified in this wave

- **Migrations (item 5):** AST scan over all 26 API + 7 agent migrations — **zero**
  multi-statement `op.execute()` calls remain. The one apparent hit
  (`a0bf8e859800`, line 56) is a single `DO $$ ... $$;` PL/pgSQL block. The
  Mac should have received the fixed files in the Waves 2+3 sync (165/165,
  2 Dec 2026); if `make dev` migrate still fails there, the failure is on
  the Mac side (stale checkout or a database created by the pre-fix
  migration), not in this repo.
- **Wiring audit:** all 157 browser BFF calls resolve to real BFF routes
  with matching methods; all BFF→backend calls resolve to real backend
  endpoints (earlier "mismatches" were script artifacts: multi-line
  decorators and template literals).

## Final test counts (2026-12-03, after all fixes)

- API `make check` (ruff + import-linter + mypy + unit): **517 passed,
  2 skipped**
- Agent `make agent-check`: **269 passed**
- Web `npm test`: **109 passed**; `npx tsc --noEmit` clean; `npm run build`
  passes
- **Total: 895 passed, 2 skipped** (baseline 868: API 506, agent 262, web 100)

## Live proof still missing — run on the Mac

Docker was not installed on this machine, so none of this was proven live
here. On the Mac, from `~/Desktop/auditmind-ai`:

```bash
make dev            # starts Postgres + Neo4j + API + agent + web
make migrate        # apply migrations (item 5 — must succeed cleanly)
make seed-sample    # load sample-data/ into the demo engagement
```

Then, signed in as the dev auditor, per component:

1. **Ingestion/OCR** — Evidence → upload a scanned PDF (image-only pages)
   and a CSV; the run must show chunks created and the PDF's text searchable.
2. **Hybrid search + Ray** — Evidence → hybrid-search a phrase from an
   uploaded document; then open Ray (top bar) on any page and ask the same
   question: the answer must cite chunk ids, and the trace must appear under
   Evidence → Retrieval traces.
3. **Ray on legacy pages** — open Findings, Fraud detection, Investigations,
   Knowledge graph, Reports, Risk, Evaluation and Administration in turn:
   each must show the Ray button in the top bar; opening it must show
   "Looking at: <section>" and answer with that context.
4. **Rule engine / ML** — Risk → run the anomaly scan; confirm findings
   appear, then confirm/disposition one and see the score change on re-run.
5. **Knowledge graph** — Knowledge graph → Resolve vendors; open a vendor's
   360 view: bank account must show masked (`••••2017`), creator/approver/
   creation date must show; run the three graph tests and confirm verdicts.
6. **Notebooks / SQL editor** — open a notebook, run a cell with a SELECT:
   real rows must return.
7. **ETL** — Pipelines → ETL tab → run the example pipeline; the run must
   record its engine (`pyspark-local` or `sqlite-compat`) honestly.
8. **Model registry / experiments** — Models → Experiments → start a run,
   log a metric while running (it must appear), complete the run, then try
   logging again (it must be rejected).
9. **Dashboards** — Dashboards → confirm widgets render real numbers;
   create a share link and open it signed out: the public page must render.
10. **Governance / audit trail** — Governance → Verify chain (must be
    intact); run an agent investigation in Ray and confirm an
    `agent.run_completed` event appears in the trail.
11. **Reports** — Reports → try generating with an unsigned finding (must
    be blocked, naming the finding); sign it, then generate.
12. **Monitoring** — Monitoring → all services healthy/ready; stop the agent
    service and confirm it shows down.
13. **Retention** — set retention to 1 year for a test engagement, then run
    `AUDITMIND_RETENTION_DATABASE_URL=<maintenance DSN> python3
    scripts/retention_enforce.py --dry-run --engagement-id <id>` (counts
    only), then `--apply`; Governance → Verify chain must still be intact
    with the truncation count shown.
14. **Eval harness** — Evaluation → run the standing eval; confirm per-case
    results and the embedded rule-engine numbers.

## Honest limits

- Nothing above was proven against live Postgres/Neo4j/LLM here; the unit
  suites use fakes for those boundaries (integration tests need Docker).
- The retention CLI has never run against a real database; the maintenance
  role SQL in its docstring has not been executed anywhere yet.
- The vendor-attribute fix only takes effect for vendors resolved **after**
  the fix; vendors resolved earlier carry no node attributes until
  re-resolved (re-running resolution is idempotent and fills them).
- ETL runs `sqlite-compat` unless pyspark is installed on the machine
  running it; a run labelled `sqlite-compat` is not proof Spark would
  accept the same SQL on a cluster.
- "PBC portal" and "proof metrics" do not exist as named features; if the
  user meant something specific by those names, it needs his description.
