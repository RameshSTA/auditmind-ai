# Data engineering in AuditMind AI

How data engineering is actually applied in this codebase — not a textbook list,
but the pipeline as it runs, with the files that implement each step.

## The pipeline, end to end

```
upload (bytes + MIME type)
  → dedupe by SHA-256 per engagement          ingestion/application/services.py
  → store blob + create document row          (same service)
  → parse to text (parser router)             ingestion/interface + parsers
  → DOCUMENT CONTRACT (new)                   ingestion/application/document_contract.py
  → chunk (structure-aware, word-budgeted)    ingestion/application/chunking.py
  → persist chunks + mark PARSED              (same service)
  → embed (sync endpoint, or async job)       retrieval/application/services.py
  → search (keyword / semantic / hybrid RRF) retrieval/application/hybrid.py
```

Every step is recorded: `IngestionService.ingest_document` writes one
`ingestion.pipeline_runs` row per attempt (status, stage, `rows_in`,
`rows_deduped`, `chunks_created`, `error`, timestamps). A duplicate re-upload
records a `succeeded` run with `rows_deduped=1` and stage `duplicate`; a parse
or contract failure records a `failed` run and marks the document `FAILED`.
Recording is best-effort — a recorder failure never breaks the upload it audits.

## 1. Contract validation at the boundary

Two validators, one pattern: check the input before any row is persisted, fail
atomically, return a structured report.

- **Transactions** — `risk/application/data_quality.py`:
  `check_transaction_records()` returns a per-record `DataQualityReport`
  (errors block the import; warnings never do — a duplicate payment is a warning
  precisely because the duplicate-payment rule needs to see it).
  `RiskService.import_transactions` runs the check first and raises
  `InvalidTransactionRecordsError` (HTTP 422) before persisting anything, and
  persists the report to `risk.data_quality_reports` either way, so failed
  imports stay auditable.
- **Documents** — `ingestion/application/document_contract.py`:
  `validate_document_text()` checks the extracted text after parsing and before
  chunking: empty text and whitespace-only text fail; text longer than
  `max_text_chars` (default 1,000,000) fails; text that would produce more than
  `max_chunks` chunks (default 2,000, counted with the real chunker, not
  estimated) fails. A failure marks the document `FAILED` and the pipeline run
  failed, and raises — the same pattern as a parse failure. Valid documents are
  unaffected: dedupe, storage, and chunking behaviour are unchanged.

Neither validator parses strings, touches the database, or calls a model. That
is deliberate: the boundary check stays pure, fast, and unit-testable.

## 2. Chunking

`ingestion/application/chunking.py` — structure-aware, word-budgeted
(`DEFAULT_TARGET_WORDS = 375`, roughly ~500 tokens at ~0.75 tokens/word; the
word budget is honestly labelled as an approximation, since no real tokenizer is
available in this environment). Paragraphs are the primary split boundary and
are never split unless a single paragraph alone exceeds the budget; a trailing
fragment below the minimum floor is merged into its predecessor. Chunks carry
`char_start`/`char_end`, which is what makes the lineage endpoint possible.

## 3. Lineage

`GET /v1/engagements/{id}/documents/{document_id}/lineage` returns the document
plus its chunks in order with character offsets. It reads chunks only — it never
touches retrieval tables — so lineage stays correct even if the embedding index
is rebuilt.

## 4. Embeddings: sync and async

- **Sync**: `POST …/documents/{id}/embeddings` (201), BGE-M3 in-process via
  `retrieval/infrastructure/bge_m3_embedding_generator.py` (`BAAI/bge-m3`,
  `vector(1024)`), upsert with `ON CONFLICT DO NOTHING` (idempotent re-runs).
- **Async**: `POST …/documents/{id}/embeddings/jobs` → **202**
  `{job_id, document_id, status: "pending"}`, work via FastAPI `BackgroundTasks`,
  `GET …/embedding-jobs/{job_id}` polls status / `embedded_count` / error.
  Jobs are persisted in `retrieval.embedding_jobs` (migration `d3a70002de02`).
  The sync endpoint is untouched; the async path never silently falls back to
  sync (a missing job store raises a clear 500 naming it).

## 5. Search and ranking fusion

Three endpoints, one ranking story: `GET …/search` (keyword), `GET
…/search/semantic` (vector), and `GET …/search/hybrid` (fused). Fusion is
reciprocal-rank fusion in `retrieval/application/hybrid.py`:
`fused_score = Σ 1/(k + rank_position)`, k=60 (Cormack–Clarke–Büttcher),
1-based rank per leg, ties broken by `chunk_id`. The old endpoints are
byte-identical in behaviour; the hybrid response exposes `rank`,
`keyword_rank`, `semantic_rank`, and `fused_score` so the fusion is inspectable,
not a black box.

## 6. Risk signals: features, ensemble, validation

`risk/application/` turns transactions into scored signals:

- `features.py` / `ml_signals.py` — feature extraction and ML signals
  (Isolation Forest, HDBSCAN cohort).
- `rules.py` — deterministic rules (including duplicate payments).
- `combiner.py` — fixed, documented ensemble weights: rule engine 0.40,
  Isolation Forest 0.30, HDBSCAN cohort 0.15, vendor graph centrality 0.15.
  Per-engagement reweighting is not implemented — the weights are constants,
  and the file says so.
- `model_validation.py` — in-app validation of the ensemble (drift/quality
  checks), so a degrading model is detected rather than assumed correct.

## 7. Tenancy and migrations

- Every table is engagement-scoped by Postgres RLS (`FORCE RLS`), with
  membership-subquery policies — tenancy is enforced in the database, not only
  in application code. The one documented exception is Neo4j, where tenancy is
  application-enforced (Neo4j has no RLS equivalent).
- Every schema change is a versioned Alembic migration with a single linear
  head (`apps/api/migrations/`, `services/agent-orchestrator/migrations/`).
  The pipeline-run / DQ-report tables are migration `d3a70001de01`; embedding
  jobs are `d3a70002de02`.

## 8. Observability

`shared/telemetry.py` and `shared/metrics.py` — trace IDs on every request,
OpenTelemetry traces/metrics pushed via OTLP to a Collector; Grafana dashboards
live under `infra/docker/grafana/`. The app never talks to Prometheus/Grafana
directly.

## What is not here yet (honest gaps)

- No rate limiting and no secrets manager (a limiter needs a shared-store
  decision first).
- No cloud IaC / image push.
- Embedding-job history list needs a backend list endpoint (the UI tracks only
  jobs it starts).
- Pipeline-run and DQ-report records are persisted, but there is no
  retention/archival policy for them yet.
