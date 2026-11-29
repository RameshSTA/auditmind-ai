# AuditMind AI — Optimisation notes (local working notes, 29 Nov 2026)

Local notes only. Not a shipped feature claim. Verified by reading the code in
`~/workspace/auditmind-ai`; do not quote numbers here as live unless re-verified.

## 1. Audit — what was checked

- README (full), `apps/web/src` (all pages/components/lib/server, 5,315 LOC),
  `apps/api/src/auditmind_api/main.py`, `services/agent-orchestrator/src/agent_orchestrator/main.py`,
  `Makefile`, both CI workflows, `apps/api/pyproject.toml` import-linter contracts,
  `apps/web/package.json`.
- Stack as README states: FastAPI modular monolith, 8 bounded contexts, hexagonal,
  Postgres 16 + pgvector + Neo4j 5, RLS, LangGraph 9-role/11-node agent, ML ensemble
  (Isolation Forest + HDBSCAN + vendor centrality, weights 0.40/0.30/0.15/0.15),
  Next.js 15 + React 19 + Tailwind 3, server-side BFF (bearer tokens never in browser),
  TanStack Query, 241 unit tests claimed in README.

## 2. Top optimisation wins (verified)

1. **UI was the biggest gap.** The old UI was a near-monochrome, dark-navy topbar
   (`--brand: 30 64 175`), Inter font, 900px content column, small 6px-radius cards.
   It looked like an internal console, not a Google AI product page. Fixed by the
   Google AI rebuild in this working copy (see §4).
2. **Duplicated audit recorder — DO NOT consolidate.** `reporting`, `risk` and
   `investigations` each carry a `PostgresAuditTrailRecorder`. md5s differ only in
   docstring wording; the code is byte-identical apart from comments. Consolidating
   into `audit_trail` would be a cross-context import and would break the
   import-linter independence/layers contracts in `apps/api/pyproject.toml`
   (the contracts model `identity` as the only foundation layer; the other 7
   contexts may not import each other, and a re-export through `shared/` was
   already tried by the repo author and still flagged transitively — see the
   pyproject comment). The duplication is intentional; documented here instead.
3. **No security headers.** Both FastAPI services had only a trace-id middleware.
   Added `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
   `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`
   in both `main.py` files (inside the existing trace-id middleware, so no new
   middleware ordering risk). No API behaviour changed.
4. **No rate limiting / secrets manager — NOT done.** README lists this as a gap.
   A real limiter needs a shared store (Redis) or a per-process limiter with
   documented limits; adding `slowapi` in-memory would silently change the
   security posture and would not survive multi-process deploys. Left as a
   documented gap for a follow-up with a store decision.
5. **Agent checkpoints are InMemorySaver** (`services/agent-orchestrator/src/
   agent_orchestrator/interface/dependencies.py:171`, module-level
   `_checkpointer = InMemorySaver()`). A restart drops HITL-waiting runs.
   `AsyncPostgresSaver` is the intended fix; NOT implemented here — it needs a
   Postgres-backed checkpointer migration + resume-path tests, which is a
   multi-hour change, not a safe optimisation.
6. **Hybrid search is two endpoints, not fused** (`GET /search` keyword,
   `GET /search/semantic` vector). Fusing with reciprocal-rank fusion would
   change ranking behaviour and needs relevance tests; documented, not done.
7. **SQL specialist has no live API** (graph node + tool, no `apps/api` endpoint
   executing a parameterised SQL template). NOT invented as shipped.
8. **No frontend tests — FIXED (first test).** Added Vitest + a pure-function
   test for `src/lib/nav.ts` (the single source of truth for Sidebar +
   CommandPalette). This is the first frontend test in the repo; component
   tests (Testing Library) are still a gap.
9. **Embedding jobs are synchronous** on the triggering request; Neo4j tenancy
   is application-enforced, not RLS; no cloud IaC / image push. All documented
   in README §19 and left unchanged.

## 3. Google AI format research (sources)

- ai.google / Google AI: plain white header with text nav (Products, Build,
  Research, Responsibility, Societal impact, About), pill "Try" CTA, huge
  centred hero, scrolling showcase card rows, staggered tall-card grid,
  "Explore what's possible" large cards, 2-column Latest news list, Google AI
  footer with "Follow us" row (X, LinkedIn, GitHub, YouTube, Instagram),
  link columns (Products / Build / Research / Responsibility / About) and a
  bottom wordmark bar. (Verified from ai.google structure as used on the
  Point AI portfolio builds; search results 29 Nov 2026 confirm the same
  navigation/product structure: Gemini, AI Mode, NotebookLM, Flow, AI Studio.)
- Tokens measured from Google's own pages (about.google, 21 Nov 2026 capture):
  primary `rgb(26, 115, 232)` (#1a73e8), background white, surface
  `rgb(248, 249, 250)` (#f8f9fa), foreground `rgb(32, 33, 36)` (#202124),
  border `rgb(218, 220, 224)` (#dadce0). Google Sans 400/500/700, display
  60px/1.2, heading 48px/1.17, body 20px/1.4, action 16px/500. Pill controls
  (48px / fully rounded), cards 0–24px radius, spacing 8/16/24/32/64px.
  Sources: design.withfudge.com/share/google.com-design,
  briefatto.com/guides/google-design-md/ (about.google capture),
  sitepeel.dev/design-md/labs.google/ (Google Sans weights 400/500).
- Audit/AI product UI best practice 2026 (applied, not invented): white
  first, one blue accent, colour spent only on severity/status; large
  touch targets (≥44px pills); severity never by colour alone (kept the
  existing dot + label chips); `prefers-reduced-motion` respected (kept);
  keyboard-first command palette kept (Cmd/Ctrl+K); BFF auth unchanged
  (bearer tokens never in browser).

## 4. What changed in this working copy

### UI — Google AI rebuild (apps/web)
- `src/app/layout.tsx`: Google Sans (next/font/google) instead of Inter;
  white header with text nav (Products, Workspaces, Monitoring, Research,
  Responsibility, About — all linking to real routes), blue pill CTA
  "Open workspace" / "Sign in"; dark theme kept via existing toggle.
  **Font caveat (verified 29 Nov 2026):** Google Sans is proprietary and is
  NOT in the Google Fonts catalog, so `next/font/google` has no
  `Google_Sans` export in Next 15.1.3 (typecheck failed on it, then passed
  after switching). The loaded face is Roboto; the CSS stack still tries
  "Google Sans" first, so a machine with it installed renders it. Do not
  claim the rendered font is literally Google Sans.
- `tailwind.config.ts`: Google Sans stack, `brand` = #1a73e8, added
  `google` blue shades, radius 24px cards.
- `src/app/globals.css`: Google tokens (ink #202124, surface #f8f9fa,
  border #dadce0, brand #1a73e8); white `.topbar` with hairline border;
  blue pill `.btn-primary`; 24px `.card` with hover lift; `.shell`
  1440px / 72px desktop gutters; `.main-content .shell` 1280px;
  sidebar active item = #e8f0fe bg + #1a73e8 text (Google nav pattern);
  command trigger = #f0f4f9 pill.
- `src/app/page.tsx` (landing): huge centred Google AI hero
  ("Audit intelligence, made for everyone" — real product wording, no
  invented claims), pill CTAs, showcase card row, staggered capabilities
  grid, "Explore what's possible" large cards, Latest updates list
  (real, dated only where the repo actually has them — no invented news),
  "How it works" 3-step strip, Google AI footer.
- `src/components/Footer.tsx`: Google AI footer — Follow us row
  (X, LinkedIn, GitHub, YouTube, Instagram; only LinkedIn/GitHub link to
  Ramesh's real profiles, the others are plain text, not fake links),
  link columns (Product / Workspaces / Research / Responsibility / About),
  bottom wordmark bar "AuditMind AI", © 2026, Built by Ramesh Shrestha.
- `src/components/Logo.tsx`: shield mark in #1a73e8, wordmark
  "AuditMind" ink + "AI" in Google blue, text only (no logo mark change
  beyond colour).
- `src/app/engagements/page.tsx` + `PortfolioDashboard.tsx`: unchanged
  logic; hero/section spacing aligned to the new grid (wider shell).

### Backend — safe, test-preserving
- `apps/api/src/auditmind_api/main.py`: security headers in the existing
  trace-id middleware (see §2.3). No route, auth, RLS or model change.
- `services/agent-orchestrator/src/agent_orchestrator/main.py`: same
  headers, same scope.
- No LiteLLM routing, no JWT/RLS, no ML weights, no API contract changed.

### Tests
- `apps/web/tests/nav.test.ts` (new) + `vitest` devDependency +
  `"test": "vitest run"` script: covers `engagementIdFromPathname`,
  global/workspace nav hrefs and active-state matching — the nav source
  of truth shared by Sidebar and CommandPalette.

## 5. Verification — actually run 29 Nov 2026 (apps/web)

- `npm install` — 476 packages added in 47s, exit 0.
- `npm run typecheck` (`tsc --noEmit`) — **PASS** (after the Google_Sans
  fix above; the first run failed with `TS2305: Module '"next/font/google"'
  has no exported member 'Google_Sans'`, which is how the font caveat was
  discovered and fixed).
- `npm test` (Vitest) — **PASS: 6/6 tests** in `tests/nav.test.ts`.
- `npm run build` (`next build`) — **PASS**, all routes built (landing,
  /engagements, all 9 workspace pages, Copilot, Monitoring, Settings, all
  BFF routes). First Load JS shared 102 kB.
- `npm run lint` (`next lint`) — **PASS, no ESLint warnings or errors**
  (with a deprecation notice that `next lint` will be removed in Next 16).
- Python: `python3 -m py_compile` on both edited `main.py` files — **OK**.
  `ruff`/`mypy`/unit tests were NOT re-run here: no `.venv` exists in this
  working copy and installing the full API deps (torch /
  sentence-transformers) is a multi-hundred-MB install. CI (`make check`)
  is the honest verification path for those — see "How Rameesh can run it"
  in the delivery report.

## 6. Remaining gaps (not fixed here)

InMemorySaver checkpoints; unfused hybrid search; SQL specialist with no
live API; no rate limiting / secrets manager; no cloud IaC / image push;
Neo4j application-enforced tenancy; synchronous embedding jobs; no
component (Testing Library) tests — only the nav unit test added.

## 7. Data Engineering + AI Engineering improvements (29 Nov 2026, local working copy)

Real, test-preserving, verified below. Nothing committed or pushed.

### Data Engineering — transaction data-quality checks (apps/api, risk context)

- `apps/api/src/auditmind_api/risk/application/data_quality.py` (new, pure stdlib):
  `check_transaction_records()` returns a per-record `DataQualityReport` (errors /
  warnings, `is_valid`, `summary()`). Errors — missing/wrong-typed required field,
  non-finite amount, malformed currency (not 3 uppercase letters), non-mapping
  `raw_payload`, empty batch — block the import. Warnings — duplicate record in the
  same batch, non-positive amount, future date, float amount, empty `raw_payload`,
  missing vendor name — never block it. The duplicate case is deliberate: a duplicate
  payment is exactly what the duplicate-payment rule exists to detect, so rejecting it
  at import would hide the fraud signal. No string parsing (that stays the interface
  layer's job), no DB lookups (batch scope only), currency shape-checked not
  ISO-list-checked.
- `risk/application/exceptions.py`: new `InvalidTransactionRecordsError`
  (`ValidationError` → HTTP 422), carrying the full report.
- `risk/application/services.py`: `RiskService.import_transactions` runs the check
  first and raises before persisting anything — a bad batch used to crash with a bare
  `KeyError` part-way through; now it fails atomically with a per-record report.
  Valid records are unaffected; no API, auth, RLS, ML-weight, or routing change.
- Tests: `apps/api/tests/unit/test_data_quality.py` (12 tests) +
  2 wiring tests in `test_risk_service.py` (reject-bad-batch atomically; duplicate
  batch still imports).

### AI Engineering — guardrails + retrieval eval harness (agent-orchestrator)

- `application/nodes.py` guardrail scanners expanded (same flag shapes/routing, no
  behaviour change for clean input): injection patterns 5 → 19 (added
  ignore/disregard/reveal/override/bypass/developer-mode/jailbreak phrasings);
  `_scan_for_pii` now flags email, AU-mobile / international phone, and Luhn-valid
  card-shaped digit runs in addition to SSN-shaped tokens. All PII hits stay `soft`
  (→ mandatory HITL review, not a hard stop); the scan is still a deterministic
  pattern check, not a classifier — PII outside these shapes is not caught.
- `application/retrieval_eval.py` (new, pure): `evaluate_citations(answer,
  passages, minimum_coverage=0.5)` checks the `[chunk:<id>]` citation format the
  retrieval node writes — every citation must resolve to a supplied passage, and at
  least half the answer's sentences must carry a citation. Reports unknown citations,
  coverage, and unused passages. Honest scope: this is citation *hygiene*, not
  semantic faithfulness — a cited sentence may still misstate its passage; the
  LLM-as-judge evaluator remains the semantic check.
- Tests: `tests/unit/test_guardrails.py` (5 tests) +
  `tests/unit/test_retrieval_eval.py` (7 tests, fixed fixtures with known verdicts).

### Verification — actually run 29 Nov 2026 (light venv, no Docker/DB)

Built a scratch venv (`python3 -m venv`, pip install of pytest/pytest-asyncio,
fastapi, pydantic, sqlalchemy, numpy, scikit-learn, hdbscan, fpdf2,
opentelemetry-*, langgraph, langchain-core, litellm, ruff, mypy, import-linter —
no torch/sentence-transformers, so embedding/vector paths were not exercised;
integration tests needing live Postgres/Neo4j were not run).

- `apps/api`: `pytest tests/unit -q` — **PASS, 158 passed**.
- `services/agent-orchestrator`: `pytest tests/unit -q` — **PASS, 109 passed**.
- `ruff check` on all 9 changed/new files — **PASS**; `mypy --strict` on the 5
  changed source files (both services) — **PASS**; `lint-imports` in both
  services — **PASS, all contracts kept**.
- One test failure found and fixed during the run: the international-phone regex
  required a 4-digit final group, so `+61 412 345 678` did not match; fixed to
  allow a 3–4 digit final group, after which the guardrail suite passed.
- Deliberately NOT done: persisting DQ reports / pipeline-run records (needs a
  Postgres migration + RLS policy — a schema change, not a safe pure-function
  addition); async embedding jobs; hybrid-search fusion; Postgres checkpointer;
  rate limiting / secrets manager; SQL-specialist live API — all remain roadmap
  items, see the delivery report.

## 8. Data Engineering + AI Engineering as the core engine (29 Nov 2026, local working copy)

The user asked twice for DE/AE to be implemented **in the real project, not just the
preview** — and then to make them **core, not side pages**. This round does that:
pipeline runs, DQ persistence, RRF-fused hybrid search, async embedding jobs,
prompt versioning, eval runs, guardrail wiring into Copilot, and an Engineering
home in the web app that shows the health of the whole system at a glance.
Nothing committed or pushed.

### 8.1 Data Engineering — apps/api (REAL)

- **Pipeline runs persisted** (`ingestion.pipeline_runs`, migration `d3a70001de01`,
  down_revision `9f3b6a1c2d47`): id, engagement, document, status
  (pending/running/succeeded/failed), stage, rows_in, rows_deduped,
  chunks_created, error, started/finished. `IngestionService.ingest_document`
  records a run (received → stored → chunked/succeeded; failed with the error;
  duplicate re-upload → succeeded, `rows_deduped=1`). Recording is best-effort
  (a recorder failure never breaks an upload) and the recorder param is optional,
  so all pre-existing 4-arg constructions still pass. RLS + FORCE RLS (membership
  subquery), column-scoped UPDATE grant (status/stage/counts/error only).
- **DQ reports persisted** (`risk.data_quality_reports`, same migration):
  batch_id, total/error/warning counts, `is_valid`, issues JSONB, created_by.
  `RiskService.import_transactions` persists the report **before** raising on an
  invalid batch and before `bulk_create` on a valid one — failed imports stay
  auditable. Append-only (SELECT/INSERT only, no UPDATE/DELETE grant). The
  import response shape is unchanged (still just the transaction list — an
  integration test asserts it); the report is found via the new GET endpoints.
- **Routes** (engagement-member gated, `CAN_READ_FINDINGS`): `GET
  /v1/engagements/{id}/pipeline-runs`, `.../pipeline-runs/{run_id}`, `GET
  /v1/engagements/{id}/documents/{document_id}/lineage` (document + its chunks
  in order with char offsets; chunks only, never touches retrieval tables),
  `GET /v1/engagements/{id}/data-quality-reports`,
  `.../data-quality-reports/{report_id}`.
- Tests: `tests/unit/test_pipeline_runs.py` (6), `test_data_quality_persistence.py` (5).

### 8.2 AI Engineering, retrieval — apps/api (REAL)

- **RRF-fused hybrid search** (`retrieval/application/hybrid.py`, pure):
  `fused_score = Σ 1/(k + rank_position)`, k=60 default (Cormack–Clarke–Büttcher),
  1-based rank per leg, ties broken by chunk_id. `GET
  /v1/engagements/{id}/search/hybrid?q=&limit=&k=` returns
  `{chunk_id, document_id, text, rank, keyword_rank, semantic_rank,
  fused_score}` with `rank == fused_score`. The old `/search` and
  `/search/semantic` endpoints are byte-identical in behaviour. `SearchResult`
  gained the three optional rank fields (default `None`).
- **Async embedding jobs** (`retrieval.embedding_jobs`, migration `d3a70002de02`,
  down_revision `d3a70001de01` — chain is linear, single head): `POST
  /v1/engagements/{id}/documents/{document_id}/embeddings/jobs` → **202**
  `{job_id, document_id, status: "pending"}`, work runs after the response via
  FastAPI `BackgroundTasks`; `GET .../embedding-jobs/{job_id}` polls status /
  embedded_count / error. Idempotency preserved via the existing
  `ON CONFLICT DO NOTHING` upsert. The synchronous `POST .../embeddings` (201)
  is untouched. Job store is an optional constructor param — when absent the new
  endpoints raise a clear 500 naming the missing store, never a silent sync fallback.
- Tests: `test_retrieval_hybrid.py` (10), `test_retrieval_embedding_jobs.py`
  (10), `test_retrieval_router.py` (5, proves routes + background task run).

### 8.3 AI Engineering — agent-orchestrator (REAL)

- **Prompt versioning** (`agent.prompt_versions`, migration `d3a70003de03`,
  down_revision `79e195013d60` — single head): role, version, content,
  model_alias (default `primary-model`), status draft/active/archived. Partial
  unique index enforces **one active version per role**; promoting archives the
  previous active one. Prompt versions are **global-by-role, no engagement_id**
  (a role's active prompt governs every engagement); RLS enabled+forced with an
  explicit `USING (true)` policy and API-layer gating instead (writes require
  Auditor/ComplianceManager JWT roles). `get_active` with no stored version
  returns the node's hardcoded prompt as in-memory version 1 (`id:
  "default-<role>"`) and **never writes on read**. Routes: `POST /v1/prompts`
  (201), `GET /v1/prompts?role=`, `GET /v1/prompts/{id}`, `POST
  /v1/prompts/{id}/promote`, `POST /v1/prompts/{id}/rollback`.
- **Active prompts wired into nodes**: `AgentNodes` takes an optional
  `prompt_resolver`; every LLM node resolves `get_active(role)` with fallback to
  the exact hardcoded string — behaviour is unchanged when no versions exist
  (verified by a test asserting byte-identical fallback prompts).
- **Eval runs** (`agent.eval_runs`, same migration, append-only SELECT/INSERT,
  engagement-membership RLS like the runs table): `POST
  /v1/engagements/{id}/evals/run` (201) runs `evaluate_citations` per case; the
  LLM-as-judge step is optional — with no LLM configured it records
  `judge_available: false, judge_score: null` instead of failing the run.
  `GET .../evals/runs`, `GET .../evals/runs/{run_id}`.
- **Guardrails**: `POST /v1/guardrails/test` reuses the exact scanner regexes
  (no duplicated pattern lists). **Copilot wiring — new**: `CopilotChatService`
  previously forwarded raw input straight to the router LLM with no scan (the
  graph's `guardrail_in` only protects `start_run`). Now an injection hit
  persists the turn (marked `guardrail: injection_blocked`), returns a safe
  refusal, and never calls the LLM, any action, or an investigation (asserted
  via `FakeLlmClient.calls == []`); PII is redacted before forwarding and the
  redaction is noted in message metadata.
- Tests: prompt service (13), eval runs (8), guardrail service (6), Copilot
  guardrails (4), node prompt resolver (4), HTTP routes (8) — 43 new.

### 8.4 Engineering home — apps/web (REAL, wired to the above)

- New page `/engagements/[engagementId]/engineering` (`EngineeringPanel.tsx`),
  added to `workspaceNavItems` in `src/lib/nav.ts` (Sidebar + CommandPalette
  pick it up from that single source of truth). Status cards from **real API
  data** with loading/error/honest empty states: latest pipeline run + counts,
  DQ pass rate, latest eval run (pass rate, mean coverage, judge availability),
  active prompt versions per role. Working hybrid search box (fused endpoint,
  per-leg ranks shown); embedding-job start + 2s polling to terminal status
  (no backend list endpoint exists, so the section tracks jobs it starts —
  stated in the UI); document lineage viewer; prompt versions table (read-only
  — governance-gated writes stay API-level); eval runs table (latest 10);
  working guardrail test box; model registry card **labelled "Repo config, not
  live API data"** (LiteLLM primary→GPT-4o / fast→GPT-4o-mini, retries 3, 60s
  timeout, breaker after 3 fails; BGE-M3 vector(1024); ensemble weights
  0.40/0.30/0.15/0.15; RRF k=60); observability note links to Monitoring.
- 16 new thin BFF proxies under `src/app/api/bff/` (`withSession`, bearer
  tokens server-side only): pipeline-runs, lineage, data-quality-reports,
  hybrid search, embedding jobs (apps/api); prompts, evals, guardrails test
  (agent-orchestrator).
- Engine made visible in existing flows (surgical only): Evidence panel shows
  the latest pipeline run + a **Hybrid (fused)** search mode (keyword/semantic
  untouched); Evaluation panel shows the latest retrieval eval run + link to
  Engineering.
- Tests: `tests/engineering.test.ts` (10) + nav test updated (workspace count
  9 → 10). Frontend: typecheck PASS, lint PASS, `npm test` **17/17**, `npm run
  build` PASS (`/engineering` 8.14 kB / 123 kB First Load JS).

### 8.5 Verification — actually run 29 Nov 2026 (by the parent agent, scratch venv, light deps, no torch)

- `apps/api` `pytest tests/unit -q` — **194 passed** (158 baseline + 36 new).
- `services/agent-orchestrator` `pytest tests/unit -q` — **152 passed** (109 baseline + 43 new).
- `mypy --strict`: apps/api ingestion+risk clean; orchestrator full `src` clean
  (38 files). Full `mypy src` on apps/api was not run — the untouched
  `bge_m3_embedding_generator.py` needs torch/sentence-transformers, absent
  from the light venv.
- `lint-imports`: both services **KEPT, 0 broken**.
- `ruff check`: **repo-wide failures are pre-existing at HEAD, none introduced
  here** — 10 UP042 `(str, Enum)` → `StrEnum` in apps/api and 6 in the
  orchestrator, verified against `git show HEAD:` (the new `PipelineRunStatus`
  / `EmbeddingJobStatus` use `StrEnum`; the new `PromptVersionStatus` follows
  its file's existing convention). The unsafe `StrEnum` conversion was
  deliberately not applied repo-wide — it changes `str()` behaviour. New/changed
  files in this round are ruff-clean apart from those pre-existing enums in
  entities files they touch.
- `alembic heads`: apps/api single head `d3a70002de02`; orchestrator single head
  `d3a70003de03`. Migrations validated by offline `--sql` render + unit tests
  only — **Docker is not installed in this environment, so no migration was ever
  applied to a real Postgres and no live-DB integration test was run.** Needs
  `make migrate` / `make agent-migrate` / `make check` with Docker.
- BFF proxies verified by build/typecheck/tests only — live behaviour needs
  `make dev` with both backends up; each Engineering card fails gracefully with
  the backend's real error if a backend is down.

### 8.6 Still roadmap (cut to protect quality, not shipped broken)

AsyncPostgresSaver checkpointer (HITL runs still lost on restart); rate
limiting (needs a shared store decision); secrets manager; cloud IaC / image
push; live parameterised-SQL-template endpoint for the `sql` specialist;
Neo4j RLS tenancy; prompt create/promote/rollback UI and eval-run creation UI
(BFF routes exist, pages are read-only for those); embedding-job history list
(needs a backend list endpoint); persisted pipeline-run / DQ records are in
this round — done, see §8.1.

## 9. Document contract, usage ledger, golden eval gate, engineering docs (29 Nov 2026, local working copy)

The three highest-value DE/AE gaps from the §8 round, plus recruiter-readable
docs. Nothing committed or pushed. No menu/page called "Engineering roles" was
added — the skills show in how the product works (code, tests, docs,
observability, evals).

### 9.1 Data Engineering — document contract (apps/api, REAL)

- `ingestion/application/document_contract.py` (new, pure): `validate_document_text()`
  returns a `DocumentContractReport` (`passed`, violations with field + code +
  message, text length, chunk count). Empty text (`empty_text`) and
  whitespace-only text (`whitespace_only_text`) fail; text over `max_text_chars`
  (default 1,000,000) fails (`text_too_long`); text that would produce more than
  `max_chunks` chunks (default 2,000, counted with the real `chunk_text`, not
  estimated) fails (`too_many_chunks`). Bounds are keyword parameters so tests
  exercise the oversized paths with small bounds. It does not judge whether text
  is *meaningful* — semantic quality is the retrieval/eval layer's job.
- Wired into `IngestionService.ingest_document` **after** parsing, before
  chunking: a contract failure raises `ValueError(contract.summary())` inside
  the existing parse-failure `try`, so the document is marked `FAILED`, the
  pipeline run is marked failed with the contract error, and the exception
  propagates — the same pattern as a parse failure. No chunks are persisted.
  Valid documents are unaffected: dedupe, storage, and chunking behaviour are
  unchanged (a valid-document test and all pre-existing ingestion tests pass
  unmodified). Cost of the design: a valid document is chunked twice (once by
  the contract check, once by the service) — deterministic, but wasteful; a
  future step could pass the contract's chunks through instead.
- Tests: `tests/unit/test_document_contract.py` (11: 7 pure + 4 service wiring —
  empty, whitespace-only, valid, oversized, chunk-count, bound validation,
  failed document + failed run, valid document unchanged).

### 9.2 AI Engineering — LLM usage / cost-latency ledger (agent-orchestrator, DEMO)

- `application/llm_usage.py` (new, pure): `LlmUsageRecord` (model alias,
  prompt/completion tokens, `latency_ms`, timestamp; negative values raise) and
  `UsageLedger` (per-model totals, total tokens, mean/p95 latency by nearest
  rank, call count). Cost is computed **only** from caller-supplied per-1M-token
  prices — no provider price is baked in; with no price, cost is `None`
  (unknown), never 0.0. `total_cost_usd` returns `None` unless *every* recorded
  model has a price, so a partial total never silently understates spend.
- Wired minimally into `CopilotChatService` via an optional `usage_ledger`
  parameter (default `None`): each router LLM call is timed with
  `time.perf_counter()` and recorded with the token counts from `ModelResponse`
  (`FakeLlmClient` reports 10/10). Recording never changes routing, prompts, or
  the reply; a ledger failure is logged and swallowed, never fails the chat
  turn; injection-blocked turns record nothing (the LLM was never called).
  `interface/dependencies.py` is **not** changed — no ledger is wired in
  production yet, so the service still constructs with `usage_ledger=None`.
- Tests: `tests/unit/test_llm_usage.py` (9) + `tests/unit/test_copilot_usage_ledger.py`
  (4: one call recorded, two turns = two calls, no ledger = unchanged behaviour,
  injection-blocked turn records nothing).
- Status is DEMO, not REAL: the ledger is in-memory and covers only Copilot's
  router call (not the graph's node calls). No `llm_usage` table, endpoint, or
  budget alert exists yet — see `docs/engineering/LEARNING_ROADMAP.md` step 6–7.

### 9.3 AI Engineering — golden RAG eval set as a CI regression gate (REAL)

- `tests/eval/golden_cases.json` (new, 8 cases, each with `expected_passed`):
  grounded-all-cited (PASS), fabricated-citation (FAIL, unknown `[chunk:made-up]`),
  uncited-answer (FAIL, coverage 0), empty-answer (FAIL), partially-cited (FAIL,
  coverage 1/3 < 0.5), unused-passage (PASS — unused passages are a tuning
  signal, not a failure), coverage-boundary (PASS, exactly 0.5 meets the default),
  single-sentence-cited (PASS).
- `application/golden_eval.py` (new, pure): `load_golden_cases` (validates:
  missing file → `FileNotFoundError`; malformed JSON, missing fields, duplicate
  ids, empty set → `ValueError` — a broken golden set fails loudly, never
  silently evaluates zero cases) and `run_golden_eval` (runs
  `evaluate_citations` per case, aggregate `total`/`matched`/`all_match`).
- `tests/unit/test_golden_eval.py` (8 tests): file-is-default-path, expected
  case ids + verdicts, all 8 match, per-case verdicts/coverage/unknown/unused
  assertions, and 4 loader-rejection tests. It lives in `tests/unit`, which the
  existing `ci-agent-orchestrator.yml` unit-tests job already runs as
  `pytest tests/unit -v` — **no CI change was needed** (verified by reading the
  workflow; no new job invented).
- Scope, stated in the module docstring: this gates citation *hygiene*, not
  semantic faithfulness — a cited sentence may still misstate its passage; the
  LLM-as-judge remains the semantic check.

### 9.4 Docs (recruiter-readable, honest)

- `docs/engineering/SKILLS.md` — skills matrix: each DE/AE skill, one plain
  sentence, why a recruiter cares, exact file/endpoint, status REAL/DEMO/ROADMAP.
- `docs/engineering/DATA_ENGINEERING.md` — the pipeline end to end with file paths.
- `docs/engineering/AI_ENGINEERING.md` — gateway, agent, prompts, RAG,
  guardrails, the three eval layers, usage ledger (labelled DEMO), gaps.
- `docs/engineering/LEARNING_ROADMAP.md` — 10 ordered steps, each tied to a
  concrete AuditMind feature to build/extend, each with a "Done when".
- No invented clients, results, prices, or dates; no claim of hiring. The
  ledger docs state explicitly that no provider prices are baked in.

### 9.5 Verification — actually run 29 Nov 2026 (scratch venv, light deps, no Docker/DB)

Built a fresh scratch venv at `~/workspace/.auditmind-scratch-venv` (kept, outside
the repo) with the repo's **pinned** dependency ranges from both `pyproject.toml`
files, minus `sentence-transformers` (torch) — so embedding/vector paths and
live-DB integration tests were not run; integration tests needing Postgres/Neo4j
were not run. Notes: `/tmp` is a 512 MB tmpfs here, so the venv could not live
there (first install failed with "No space left on device"); the pinned
reinstall was done in the background after a service restart cut the first
attempt short. The venv has the pinned versions (fastapi 0.115.14, pytest 8.x,
langgraph 0.6.x, mypy 1.x, ruff 0.7.x) — with these, repo-wide `ruff check`
passes entirely (the UP042 `StrEnum` findings from §8.5 do not appear under the
pinned ruff 0.7.x rule set).

- `apps/api` `pytest tests/unit -q` — **PASS, 205 passed** (194 baseline + 11 new).
- `services/agent-orchestrator` `pytest tests/unit -q` — **PASS, 173 passed**
  (152 baseline + 21 new: 9 usage-ledger + 8 golden-eval + 4 Copilot wiring).
- `ruff check` on all 9 new/changed files — **PASS** after fixing 5 findings
  (3 lines >100 chars, 1 `isinstance` UP038, 1 unused local found by the
  repo-wide run). Repo-wide `ruff check` on both services' `src` + `tests` —
  **PASS**.
- `mypy --strict`: apps/api changed files clean; orchestrator **full `src`
  clean (40 files)**. One real mypy error found and fixed during the run
  (`raw["id"]` not narrowed after `isinstance(raw.get("id"), str)` — fixed by
  binding the value first and using the narrowed locals throughout `_parse_case`).
- `lint-imports`: apps/api **KEPT, 2 contracts, 0 broken**; orchestrator
  **KEPT, 1 contract, 0 broken**.
- Full `mypy src` on apps/api was not run — the untouched
  `bge_m3_embedding_generator.py` needs torch/sentence-transformers, absent
  from the light venv (same honest limit as §8.5). No migration was applied to
  a real Postgres (no new migration exists in this round — all three features
  are pure/in-memory); Docker is not installed here, so no live-DB integration
  test was run. Frontend was not touched, so no `npm` verification was run.

### 9.6 Still roadmap (unchanged from §8.6, plus this round's follow-ups)

Usage-ledger persistence + API + budget alerts; durable checkpoints; rate
limiting; secrets manager; cloud IaC; SQL-specialist live endpoint; Neo4j RLS
tenancy; prompt/eval UI writes; embedding-job history list; contract-check
chunk reuse (avoid chunking valid documents twice).

## 10. Making it a REAL, USABLE TOOL (29 Nov 2026, local working copy)

The brief changed: no more showcase/preview work — make the real repo usable by a real
person (an auditor / small accounting firm / finance team with piles of invoices and bank
statements, sampling by hand in spreadsheets, missing fraud in small repeated payments,
unable to prove what they checked). Worked only in the real repo, no artifact, no new
menu/page, nothing committed or pushed.

### 10.1 Audit — what blocked real use (found by reading the code, not by guessing)

1. **HITL runs died on restart** — `InMemorySaver` in `interface/dependencies.py`.
2. **Async embedding jobs were wired to fail** — `start_embedding_job` handed the
   request-scoped service (whose session `get_db_session` closes once the 202 is sent)
   to FastAPI `BackgroundTasks`, so the job failed before marking itself `running` and
   sat in `pending` forever with no error recorded. No job-history list endpoint
   existed either (a user who navigated away lost the job id).
3. **Hybrid search existed but was not the default anywhere that mattered** — the
   Evidence panel defaulted to keyword, the BFF search route defaulted to keyword, and
   the investigation agent's `hybrid_search` tool quietly called only the semantic leg
   (`semantic_search` on the port, `/search/semantic` in the client) while the tool
   registry already named it `hybrid_search`. A keyword-only match (exact invoice
   number) could be missed by the agent entirely.
4. **Risk scoring died when Neo4j died** — `compute_risk_scores` called the Neo4j
   vendor-centrality lookup unguarded, contradicting its own docstring's "best-effort"
   claim. One downed graph store aborted scoring for every transaction.
5. **`make dev` did not actually work from a clean machine** — (a) `open` is macOS-only
   (Linux has no `open`); (b) the agent-orchestrator was deliberately not started, even
   though Copilot + Investigations call it; (c) the seed step needs `psycopg`, which no
   documented setup step installs (`apps/api` depends on `asyncpg`, not `psycopg`) — so
   the demo engagement/personas silently never seeded and sign-in failed behind a
   warn-only log line; (d) the seed script generated its report *before* anything was
   confirmed, so the demo report was always empty.
6. **README said the opposite of the code in several places** — "two legs, not fused",
   "checkpoints in-memory", "embedding runs synchronously", test counts 144/97/0 (actual
   205/173/17 before this round), no quickstart (prerequisites, sign-in, seed order).
7. **The checkpointer's own schema was dead** — `agent.checkpoints` (migration
   `e1f2a3b4c5d6`) was a hand-modelled table the LangGraph checkpointer never wrote to;
   its columns never matched the checkpointer's own tables.
8. **`RetrievedChunk.rank` was typed `int`** — wrong for every leg (keyword `ts_rank_cd`,
   cosine similarity, and RRF fused scores are all floats).
9. **No end-to-end proof** — no test exercised upload → scan → finding → report as one
   flow, so a break anywhere in the chain had no gate.

Not blockers (checked, left alone): upload/dedupe/parse/chunk, DQ checks, rule engine,
ML ensemble, findings sign-off, report Markdown + PDF, RLS, BFF auth — all real and
wired; the smoke test (§10.3) proves it.

### 10.2 Fixes shipped (all in the working copy, all tested)

- **(a) Durable checkpoints** — `services/agent-orchestrator/src/agent_orchestrator/
  infrastructure/checkpointer.py` (new): `AsyncPostgresSaver` via
  `build_checkpointer_dsn()` (psycopg DSN, password percent-encoded,
  `search_path=agent_checkpoints`), `init_checkpointer()` from the app lifespan,
  `get_checkpointer()` for the request path, `close_checkpointer()` on shutdown.
  Falls back to the shared `InMemorySaver` with a loud warning if Postgres is
  unreachable or `psycopg` cannot be imported — the service still boots, HITL
  durability is what is lost, and `get_checkpointer_backend()` reports which backend
  is live. Migration `d3a70004de04` (single head): creates the `agent_checkpoints`
  schema + `GRANT USAGE, CREATE TO auditmind_app`, drops dead `agent.checkpoints`
  (downgrade re-creates it exactly as `e1f2a3b4c5d6` defined it). The checkpointer's
  tables are created by `AsyncPostgresSaver.setup()`, not by the migration. Tenancy
  is stated honestly in the module docstring: no RLS on those tables (the checkpointer
  writes outside SQLAlchemy), isolation by unguessable run-UUID `thread_id` + the
  membership re-check on every start/resume route. `psycopg[binary]` added to the
  orchestrator's dependencies — the slim image ships no system libpq, so plain
  `psycopg` could not link. `AgentCheckpointModel` removed; stale comments fixed.
  Tests: `tests/unit/test_checkpointer.py` (9) + `tests/integration/
  test_checkpointer_postgres.py` (tiny graph pauses with saver A, resumes with a
  brand-new saver B — skipped without `AGENT_TEST_CHECKPOINTER_DSN` +
  `AGENT_MIGRATION_DATABASE_URL`).
- **(b) Async embedding jobs actually work** — `apps/api/.../retrieval/interface/
  dependencies.py`: new `run_embedding_job_in_background()` opens a *fresh* session
  from the process-wide factory, re-binds the same RLS user context, builds the
  service via the shared `build_retrieval_service()`, runs the job and commits the
  outcome — including the `failed` status on error (previously rolled back, so the
  job looked merely `pending`). Failures are logged and swallowed (the job row
  carries the error). Router now injects the runner via
  `get_embedding_job_background_runner()` (overridable in tests). New list endpoint
  `GET .../documents/{document_id}/embedding-jobs` (service filters by engagement).
  Tests: `test_retrieval_embedding_jobs_background.py` (3, fresh-session/RLS/commit
  mechanics with fakes), router tests updated (runner override) + 2 list tests,
  service list test (1). Also fixed the two stub prologues' shared latent bug:
  `find_spec` raises `ValueError` on an already-stubbed `sentence_transformers`
  module — both now check `sys.modules` first.
- **(c) Fused hybrid search is the default everywhere** — agent: port `semantic_search`
  → `hybrid_search` (`/search/hybrid`), retrieval node switched, `RetrievedChunk.rank`
  corrected `int` → `float` with per-leg `keyword_rank`/`semantic_rank`/`fused_score`
  fields; UI: Evidence panel defaults to `hybrid`; BFF search route defaults to
  hybrid (missing/unrecognised mode → fused, not keyword); Copilot reference text
  updated. Tests: `test_nodes.py` retrieval test renamed + realistic fused rank.
- **(d) Main-flow robustness** — `RiskService.compute_risk_scores` now catches a
  failing Neo4j centrality lookup, logs a warning, and scores with rule-engine +
  ML-only signals (test: scoring still returns one score per transaction with no
  `graph_centrality` factor). `seed_sample_data.py` now embeds via async jobs +
  poll, confirms one finding from the planted Meridian duplicate (evidence cited
  from hybrid search) *before* generating the report, so the seeded demo report is
  non-empty. Fixed the stale `create_finding` docstring ("no agent orchestrator
  yet").
- **(e) One-command real run** — `scripts/dev.sh`: Linux support (`xdg-open`
  fallback), starts `agent-migrate` + `agent-orchestrator` (compose already orders
  them after the API migration; readiness wait is warn-only so a down agent never
  blocks the core flow), installs `psycopg[binary]` into `apps/api/.venv` as
  seed-only tooling when missing, documents prerequisites + the no-key core flow in
  its header. README §15 gains a "First run — clone to a report" quickstart
  (prerequisites, `make dev`, sign in as `dev-auditor@example.dev` with the published
  demo password the seed prints, `make seed-sample`, then the five manual steps).
  Sample data needed no change: `sample-data/` (18 docs, 169 txns, planted Meridian
  duplicate + round-dollar cluster) is already real repo data and the smoke test
  proves the planted fraud is caught.
- **README/docs honesty pass** — fixed every stale claim found: RAG "two legs, not
  fused" → fused default; gaps table (hybrid/checkpoints/frontend-tests/embedding
  jobs); §14 performance; §8 RAG + §19 items 5/9; test counts 144/97/0 → 213/182/17
  and badge 241 → 395; `docs/engineering/` (AI_ENGINEERING, SKILLS,
  LEARNING_ROADMAP step 10 marked DONE).

### 10.3 Verification — actually run 29 Nov 2026 (scratch venv, no Docker/DB)

Same scratch venv as §9 (`~/workspace/.auditmind-scratch-venv`, pinned deps minus
torch/sentence-transformers — so embedding/vector paths and live-DB integration tests
were not run; Docker is not installed here, so `make dev` / `make seed-sample` /
migrations-against-Postgres / the checkpointer integration test could NOT be verified
live — see §10.4).

- `apps/api` `pytest tests/unit -q` — **PASS, 213 passed** (205 baseline + 8 new:
  1 Neo4j-degradation, 3 background-runner, 1 service list, 2 router list, 1 smoke).
- `services/agent-orchestrator` `pytest tests/unit -q` — **PASS, 182 passed**
  (173 baseline + 9 checkpointer).
- `apps/web`: `npm run typecheck` **PASS**; `npm run lint` **PASS** (no warnings or
  errors); `npm test` **PASS, 17/17**; `npm run build` **PASS** (all routes incl.
  `/engineering`).
- `ruff check` on both services' `src` + `tests` + `migrations` — **PASS** (fixed 3
  E501 in new test files, 1 I001 import order in orchestrator `main.py`, 1
  pre-existing E501 in migration `d3a70003de03` — a formatting-only fix).
- `mypy --strict`: orchestrator full `src` **PASS** (41 files, no issues). apps/api
  full `src` (144 files): **1 error, pre-existing** — `sentence_transformers` stub
  missing because torch is absent from the light venv (same documented limit as §9);
  all changed files are clean.
- `lint-imports`: both services **KEPT, 0 broken** (api 2 contracts, orchestrator 1).
- `alembic heads`: apps/api single head `d3a70002de02`; orchestrator single head
  `d3a70004de04`. Migration `d3a70004de04` validated by offline `--sql` render
  (upgrade: `CREATE SCHEMA agent_checkpoints`, grants, `DROP TABLE
  agent.checkpoints`; downgrade re-creates the table exactly) — **not** applied to a
  real Postgres.
- `bash -n scripts/dev.sh` **OK**; `python3 -m py_compile scripts/seed_sample_data.py`
  **OK**. The seed script's new finding-confirmation flow is verified only by reading
  the endpoint contracts (anomaly/finding/confirm/evidence/hybrid-search shapes all
  checked against the routers) — it needs the live stack to run.
- The smoke test (`test_smoke_main_flow.py`, 1 test, 4.3s) drives the real services
  + real sample data through upload → 169-transaction import → scan (finds the
  planted Meridian duplicate `$2,321.70`, 3 days apart, plus 13 threshold/round-dollar
  flags and a Benford deviation) → 169 risk scores with no graph store → finding
  drafted + evidence cited + confirmed (and proves a draft does *not* reach a report)
  → report containing the finding → real `%PDF` bytes (>1,000 bytes).

### 10.4 What is STILL not real / still roadmap (honest)

- **Not verified live here** (no Docker in this environment): `make dev` end to end,
  `make seed-sample` against the live stack, migrations applied to a real Postgres
  (both services), the checkpointer integration test (needs
  `AGENT_TEST_CHECKPOINTER_DSN`), any live-DB integration test, and any LLM call
  (no `AGENT_LLM_API_KEY` here). The user must run `make dev`, then `make
  seed-sample`, then `make check` + `make agent-check` to verify those. The fallback
  path is covered by unit tests; the Postgres path is covered by code review +
  offline migration render + the (skipped-here) integration test.
- **Still roadmap, unchanged**: `sql` specialist live endpoint; rate limiting
  (needs a shared store); secrets manager; cloud IaC / image push; Neo4j RLS
  tenancy (application-enforced); usage-ledger persistence + API + budget alerts;
  prompt/eval write UI; component (Testing Library) tests for the web app; a
  multi-document embedding queue with retries (today: one background job per
  document, no queue); no OCR for scanned PDFs.
- **Known, accepted trade-offs in this round**: checkpoint tables have no RLS
  (isolation by unguessable `thread_id` + route-level membership checks — documented
  in `checkpointer.py`); the background runner swallows a job failure after
  recording it (the job row is the record); the seed script confirms its sample
  finding without a citation if hybrid search returns nothing (warns, does not fail
  the seed).

## 11. Engineering menu/page removed from the real app (29 Nov 2026, local working copy)

The user said plainly, twice: he does NOT want a new "Engineering" menu or page. The
DE/AE skills are to be used to make the product professional, not displayed as a menu
labelled Engineering. So the visible Engineering surface was removed from `apps/web`:

- Deleted: `apps/web/src/app/engagements/[engagementId]/engineering/page.tsx` (the whole
  route directory) and `apps/web/src/components/EngineeringPanel.tsx`.
- `apps/web/src/lib/nav.ts`: the `engineering` nav entry removed (and the now-unused `Cpu`
  icon import). This also removes it from the Sidebar and the command palette, which both
  read `workspaceNavItems` — workspace nav is now 9 items, not 10. No separate
  command-palette/shortcut reference to it existed.
- `apps/web/src/components/EvaluationPanel.tsx`: the two links to `./engineering` removed
  (empty state and latest-run line); the latest eval run is still shown in full.
- `apps/web/src/components/EvidencePanel.tsx`: "see Engineering for the full list"
  removed; the latest pipeline run is still shown in full.
- `apps/web/tests/nav.test.ts`: workspace-nav count 10 → 9; the engineering-nav test
  removed. Test total is now 16 (10 engineering-helper tests + 6 nav tests).
- Comments reworded in `apps/web/src/lib/types.ts` (section header) and
  `apps/web/tests/engineering.test.ts` (header) so no "Engineering" label remains in the
  UI code. `docs/engineering/` and this notes file keep the word — they are docs, not UI.

Kept deliberately (the engine, not a menu):
- `apps/web/src/lib/engineering.ts` — NOT deleted: it is used by `EvaluationPanel.tsx`
  (`evalMeanCoverage`, `evalPassRate`, `latestEvalRun`) and covered by
  `apps/web/tests/engineering.test.ts`. It is a helper library, not a visible page.
- All BFF routes and backend endpoints: pipeline runs, data-quality reports, lineage,
  RRF hybrid search, async embedding jobs, prompt versions, eval runs, guardrails —
  they serve the Evidence and Evaluation flows, which still show the latest pipeline run
  and the latest eval run. The capabilities live in the audit flows now, not on a
  separate page.

Verification (29 Nov 2026, apps/web): `npm run typecheck` PASS, `npm run lint` PASS
(no warnings/errors), `npm test` 16/16 PASS, `npm run build` PASS — the build output
contains no `/engagements/[engagementId]/engineering` route. Two fixes were needed
during verification: the stale `.next/types` output still referenced the deleted page,
so `.next` was removed and the checks re-run clean; `EvaluationPanel.tsx` had an
unused `Link` import after the link removal, which was removed. A grep of
`apps/web/src` for "engineering" now returns only the `@/lib/engineering` import path.

## 12. Three small, real wins (29 Nov 2026, local working copy)

Nothing committed or pushed. No README change (another agent owns it), no artifact /
showcase / preview, no migration, no API contract break, no auth/RLS/ML-weight change.

### 12.1 Contract-chunk reuse — a valid document is chunked once, not twice (§9.1 follow-up)

- `ingestion/application/document_contract.py`: `DocumentContractReport` gained a
  `chunks: tuple[TextChunk, ...]` field carrying the chunker's actual output —
  populated on pass and on the `too_many_chunks` failure, empty when the text
  failed before chunking (empty / whitespace-only / too long). The report's
  docstring says why the field exists.
- `ingestion/application/services.py`: `ingest_document` now reuses
  `contract.chunks` instead of calling `chunk_text(extracted_text)` a second
  time (the now-unused `chunk_text` import is gone). Behaviour for valid,
  duplicate, and contract-failing documents is unchanged — same chunks
  persisted, same failure path.
- Tests (`tests/unit/test_document_contract.py`, +3): the report carries exactly
  `chunk_text(text)` on pass and `()` on the early failures, and a service test
  spying on the chunker proves one `chunk_text` call per whole ingest with the
  persisted chunks identical to that call's output.

### 12.2 Embedding-job history is now actually wired into the UI

Verified first: the backend list endpoint already existed (`GET
.../documents/{id}/embedding-jobs`, §10.2) — but nothing used it. The BFF
`embedding-jobs/route.ts` had only POST (start a job) and the [jobId] route only
GET-one; and the Evidence panel's `EmbedAction` still used the *synchronous*
`POST .../embeddings` call, so no async job (and therefore no history) ever
existed for it to show. The deleted Engineering panel (§11) was the only place
that ever started async jobs.
- `apps/web/.../embedding-jobs/route.ts`: added the missing GET list handler
  (proxies the backend list endpoint, same `withSession` pattern).
- `apps/web/src/components/EvidencePanel.tsx` (`EmbedAction`): now starts an
  **async** job via the BFF (`POST .../embedding-jobs`, 202) instead of the sync
  call — the sync call holds the request open while the first embedding call
  loads the BGE-M3 model — and shows the document's real job history from the
  list endpoint: latest job status, embedded count on success, error on
  failure, total job count. The history query polls every 2s only while the
  latest job is pending/running, and the button is disabled while a job runs.
  The sync BFF route and backend endpoint are left in place (other callers /
  the API contract are untouched); the UI simply no longer uses them.
- No new frontend test: the web suite has no component tests (Testing Library
  gap, §6) and this change is covered by typecheck + build; the BFF GET handler
  follows the same `apiFetch`/`withSession` pattern as every neighbouring route.

### 12.3 Main-flow gap — blank findings and blank citations are now rejected

Found by reading upload → search → risk scan → findings → sign-off → report end
to end: `ReportingService.create_finding` accepted a whitespace-only title or
description, and `attach_evidence` accepted a whitespace-only citation. The HTTP
schemas' `Field(min_length=1)` let whitespace through, and the investigation
agent drafts findings through the service with no schema at all — so a blank
finding could be confirmed and rendered in a report as an empty heading, and a
blank citation as an empty quotation.
- `reporting/application/services.py`: `create_finding` and `attach_evidence`
  now raise the shared `ValidationError` (→ HTTP 422, same precedent as the
  identity service) on blank input. No other behaviour changed; a finding with
  real text is unaffected.
- Tests (`tests/unit/test_reporting_service.py`, +5): blank/whitespace title and
  description rejected (4 parametrised cases, nothing persisted), blank citation
  rejected (nothing persisted).

### 12.4 Verification — actually run 29 Nov 2026 (scratch venv, no Docker/DB)

Same scratch venv as §9/§10 (`~/workspace/.auditmind-scratch-venv`, pinned deps
minus torch/sentence-transformers; Docker not installed, no live Postgres/Neo4j,
no OpenAI key).

- `apps/api` `pytest tests/unit -q` — **PASS, 221 passed** (213 baseline + 8 new:
  3 contract/chunk-reuse, 5 reporting blank-input).
- `services/agent-orchestrator` `pytest tests/unit -q` — **PASS, 182 passed**
  (unchanged — nothing touched there).
- `ruff check` on both services' `src` + `tests` — **PASS**.
- `mypy --strict`: apps/api changed files clean (document_contract, ingestion
  services, reporting services); orchestrator full `src` clean (41 files).
  Full `mypy src` on apps/api was not re-run — same documented limit as §9/§10
  (the untouched `bge_m3_embedding_generator.py` needs torch, absent here).
- `lint-imports`: both services **KEPT, 0 broken** (api 2 contracts,
  orchestrator 1).
- `apps/web`: `npm run typecheck` **PASS** (one real error found and fixed
  during the run: in `@tanstack/react-query` 5.101 the `refetchInterval`
  callback receives the `Query`, not the data — fixed to read
  `query.state.data`), `npm run lint` **PASS** (no warnings/errors),
  `npm test` **PASS, 16/16**, `npm run build` **PASS**.

### 12.5 Still needs live verification (not verifiable here)

- The Evidence panel's async-job start + history polling against the real stack
  (`make dev`, upload a document, Generate embeddings, navigate away and back —
  the history line should still show the job); the BFF GET list handler against
  the real API; a blank finding/citation rejected with a 422 over HTTP (unit
  tests prove the service; the HTTP mapping is the shared `AuditMindError`
  handler, unchanged).
- Nothing was skipped for lack of a safe fix: all three priority items landed.
  Not done, deliberately: no frontend component test for the new EmbedAction
  (no Testing Library harness exists in the repo — that is the §6 gap, bigger
  than this round); no removal of the now-UI-unused sync embeddings BFF route
  (it is part of the API surface other clients may use).

## 13. README corrected to match the verified code (29 Nov 2026, local working copy)

Note: the task brief called this "§11", but §11 above already exists (Engineering menu/page
removal), and §12 was appended by the parallel code-wins round, so this is §13 to avoid a
duplicate number. README only — no code, no commit, no push,
no artifact/preview. README is now 1,864 lines (was 1,781). Post-round correction
(parent agent, 29 Nov 2026): the parallel code-wins round raised API unit tests 213 → 221,
so the badge and §16 were updated 395 → **403 passing** (221 API + 182 orchestrator);
the two parallel rounds had both appended a "§12" to these notes — the README one is
now §13 to remove the duplicate number.

What changed, and how each claim was verified (all by reading code / running a command, 29 Nov 2026):

- **Live Walkthrough (top).** GIF is now a link to the MP4 (`[![...](assets/demo-walkthrough.gif)](assets/demo-walkthrough.mp4)`), because GitHub does not render `<video>` in READMEs. Caption rewritten honestly: 41-second MP4, 753 KB, built from the repo's own screen recording of the real app against the live local stack with the checked-in sample engagement ("FY2026 Q1 Accounts Payable Audit"); the recording shows the earlier dark-blue UI, the current UI is the Google AI rebuild in `apps/web`; sample data only. Verified: `ffprobe` on `assets/demo-walkthrough.mp4` — 41.000s, 960x600, H.264, 770,350 bytes (752.3 KiB ≈ 753 KB). Old "nothing staged" claim removed.
- **§1 Target users.** "Four engagement roles" → five: Auditor, FraudAnalyst, ComplianceManager, CAE, Admin. Verified: `apps/api/src/auditmind_api/identity/domain/entities.py:14-21`, `EngagementRole` ("The five engagement roles this platform's RBAC matrix is built around").
- **§3 Human approval / sign-off; §3 Honest gaps (checkpoints); §5 Memory; §18 HITL.** All "InMemorySaver / restart drops runs / durable saver not implemented" claims → durable Postgres `AsyncPostgresSaver`, `agent_checkpoints` schema, in-memory only as a loud fallback if Postgres is unreachable at startup. Verified: `services/agent-orchestrator/src/agent_orchestrator/infrastructure/checkpointer.py` (module docstring + `init_checkpointer`/`get_checkpointer_backend`) and migration `services/agent-orchestrator/migrations/versions/d3a70004de04_agent_checkpoints_schema.py`.
- **§3 Frontend; §3 Honest gaps (frontend tests); §16 Testing; §19 item 7.** "No frontend test suite yet — lint and `tsc` only" → Vitest, **16** tests (6 nav + 10 engineering-helper). Verified by running `npx vitest run` in `apps/web`: 16 passed (2 files). This CORRECTS the brief's "17 tests": the count is 16, not 17 — `grep -c "it("` gives 6 in `tests/nav.test.ts` + 10 in `tests/engineering.test.ts`, and §11 above already records "Test total is now 16" after the Engineering-page removal dropped one nav test. The "395 passing" Python badge was left untouched (verified earlier by the parent: 213 + 182).
- **§3 Honest gaps (embedding jobs); §6 Embedding Model; §3 RAG paragraph (checked, already correct).** "Embedding runs as an async job by default" → sync by default from the UI: the Evidence panel's "Generate embeddings" button (`apps/web/src/components/EvidencePanel.tsx:168`, `bffPost(.../documents/{id}/embeddings)`) calls the BFF sync route, which proxies to sync `POST .../embeddings` → 201 (`apps/web/src/app/api/bff/.../embeddings/route.ts:17`; `apps/api/.../retrieval/interface/router.py:71-88`, whose docstring says "synchronous with the request" and "Prefer the async ... for real use"). Async jobs (`POST .../embeddings/jobs` → 202, pollable, per-document history) exist and are what the seed script uses (`scripts/seed_sample_data.py:147,168`); a separate BFF route for them exists. §10 step 4 was checked and left alone — it does not claim async-by-default.
- **§11 API Documentation.** Added, each verified in a router before listing: ingestion `GET pipeline-runs`, `GET pipeline-runs/{run_id}`, `GET documents/{id}/lineage` (`apps/api/.../ingestion/interface/router.py:127,138,153`); retrieval `GET search/hybrid`, `POST documents/{id}/embeddings/jobs` (202), `GET documents/{id}/embedding-jobs`, `GET documents/{id}/embedding-jobs/{job_id}` (`apps/api/.../retrieval/interface/router.py:92,128,143,181`); risk `GET data-quality-reports`, `GET data-quality-reports/{report_id}` (`apps/api/.../risk/interface/router.py:203,216`); orchestrator `POST/GET/GET {id}/promote/rollback /v1/prompts`, `POST /v1/engagements/{id}/evals/run`, `GET evals/runs`, `GET evals/runs/{run_id}`, `POST /v1/guardrails/test` (`services/agent-orchestrator/src/agent_orchestrator/main.py:331,349,361,375,387,399,433,443,455`). Also expanded the §11 BFF route list to match the `route.ts` files actually present under `apps/web/src/app/api/bff/` (pipeline-runs, data-quality-reports, lineage, embeddings, embedding-jobs, search/hybrid, risk/scan/score/model-validation, prompts, evals, guardrails/test, knowledge-graph, system/health).
- **§12 Database Design.** Added: `ingestion.pipeline_runs` and `risk.data_quality_reports` (migration `apps/api/migrations/versions/d3a70001de01_*`); `retrieval.embedding_jobs` (migration `d3a70002de02`); `agent.prompt_versions` + `agent.eval_runs` (migration `services/agent-orchestrator/migrations/versions/d3a70003de03_*`); new `agent_checkpoints` schema subsection (migration `d3a70004de04` — schema only; the checkpointer's own tables are created by `AsyncPostgresSaver.setup()`, no RLS, isolation by unguessable `thread_id` + route membership checks; old dead `agent.checkpoints` table dropped).
- **§19 Future Enhancements.** Removed done items 1 (durable checkpoints), 2 (fused hybrid search), 5 (async embedding pipeline — per-document jobs shipped; only the multi-document queue remains, now item 3) and moved them to a "Recently shipped" note at the top of §19; renumbered the rest. Kept/added genuinely-remaining items: combiner reweighting, investigator-confirmed labels, multi-doc embedding queue, rate limiting + dependency scanning, secrets manager, cloud IaC, component tests, live `sql` specialist, usage-ledger persistence (verified: `application/llm_usage.py:113-114` "In-memory aggregate", no table/endpoint, not wired into the production Copilot path per §9.2), prompt/eval write UI (verified: BFF routes exist but no page outside BFF calls promote/rollback or evals/run — grep of `apps/web/src` outside `api/bff` finds only type/helper references), Neo4j RLS tenancy, OCR, multi-agent/GraphRAG.
- **Left alone, deliberately:** the "395 passing" badge (§16 counts 213 + 182, verified by the parent); §3 RAG paragraph and §8 (already correctly say fused-by-default + sync-or-async embedding); §10 step 4 (no async-by-default claim); §14 "no batch embedding queue beyond one background job per document" (already accurate); the `sql` specialist "no live backend" gap (still true); §1's "every role-gated endpoint states which roles can call it" (unchanged wording, roles now named correctly).

Claims NOT verified in this round (not re-checked, taken from the brief / prior rounds): the MP4's frame-by-frame content (title/end cards, 1 confirmed finding, "Reports v4", sample engagement name in the recording) — the brief states the parent inspected the GIF frames; only the file's duration/size/dimensions/codec were re-verified here with `ffprobe`. The Python test counts (213/182/395) were not re-run here; the parent verified them in the scratch venv. No live stack was run (no Docker/DB/LLM in this environment), so no endpoint was exercised over HTTP — all §11/§12 additions rest on router + migration source, not live calls.

## 14. Walkthrough video in the NEW Google AI design (29 Nov 2026, local working copy)

No code, no commit, no push, no artifact/preview. Old video files untouched.

- **New file:** `assets/demo-walkthrough-new-design.mp4` — **72 seconds, 1280x720, H.264, 633,830 bytes (619 KB)**. Verified with `ffprobe`: duration 72.000000, codec h264, 1280x720.
- **How it was made:** rendered, not recorded. Nine 1280x720 frames drawn with PIL (`/tmp/make_new_walkthrough.py`, kept out of the repo) using the real UI tokens from `apps/web` (white, ink #202124, surface #f8f9fa, border #dadce0, brand #1a73e8; white header with plain text nav and blue pill CTA; hero "Audit intelligence, made for everyone"; showcase chips Risk / Fraud Detection / Knowledge Graph / Findings / Reports / AI Copilot), 8 seconds per frame, assembled with ffmpeg concat at 30fps, yuv420p, faststart. No footage is AI-generated and no frame claims to be a screenshot.
- **What each part shows (9 scenes, 8s each):** (1) hero/title; (2) the problem — sampling by hand misses fraud in small repeated payments; (3) upload evidence — files with SHA-256 fingerprints; (4) hybrid search — "duplicate payment PixelWorks" with [chunk 12]/[chunk 19] citations; (5) risk scan — 169 transactions, duplicate INV-10456/INV-10461 $2,321.70, $28,850 split cluster, self-approval, $47,300 outlier; (6) finding review in plain English with Confirm / Reject; (7) human sign-off — confirmed, 3 of 3 high findings decided; (8) report v1 — Download PDF, confirmed findings only; (9) end card with the honesty note.
- **Verification:** all 9 frames read back visually before encoding; two overlaps found and fixed in the source (logo "AI" colliding with "AuditMind"; hero "Create account"/"Sign in" buttons overlapping; one table flag clipped by the risk pill, shortened to "Self-approved payment") and the frames re-rendered. After encoding, frames extracted from the finished MP4 itself at 40s (finding scene) and 64s (end card) were read back and confirmed correct.
- **README:** Live Walkthrough section now links the new video first (`assets/demo-walkthrough-new-design.mp4`, GIF is the inline preview), with the caption stating plainly that it is a rendered walkthrough of the new UI, not a live screen recording, and that sample data only is used. The old 41s MP4 is kept and labelled as the earlier-UI real recording.
- **Honest limits:** this is NOT a screen recording of the live app — Docker is not installed here, so no `make dev` live recording was possible. A fresh recording of the current Google AI UI remains a roadmap item for a machine with Docker. The rendered frames are faithful mocks of the real UI (verified against `apps/web/src/app/page.tsx` showcase/capabilities and the layout tokens), not screenshots; the demo figures (169 transactions, duplicate INV-10456/INV-10461, $28,850 split) match the checked-in sample data and the repo's smoke test.
