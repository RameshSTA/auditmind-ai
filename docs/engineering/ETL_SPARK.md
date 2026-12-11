# ETL — Spark SQL pipelines (Phase 7)

## What it is

The `etl` bounded context in `apps/api` (`apps/api/src/auditmind_api/etl/`) runs
medallion pipelines over an engagement's own evidence: bronze (the engagement's
projected rows — document/chunk/transaction/finding summaries) → silver
(cleaned, typed) → gold (aggregates the dashboards read). It follows the same
hexagonal layout as the rest of the API: domain entities and ports, an
application runner/service, Postgres infrastructure, and a FastAPI router —
enforced by the import-linter contracts in `apps/api/pyproject.toml`.

## The SQL

The Spark SQL text lives as files, not strings in Python, under
`apps/api/src/auditmind_api/etl/sql/` (shipped with the package via
`[tool.setuptools.package-data]`):

| File | Stage | Produces |
|---|---|---|
| `silver_documents.sql` | `silver_documents` | Cleaned document rows |
| `silver_chunks.sql` | `silver_chunks` | Cleaned chunk rows |
| `gold_findings_by_severity.sql` | `gold_findings_by_severity` | Finding counts per severity |
| `gold_risk_by_vendor.sql` | `gold_risk_by_vendor` | Transaction counts, mean/max amount per vendor |

The SQL is written in a portable Spark SQL / SQLite subset (plain `SELECT`,
common aggregates, `COALESCE`/`CASE`) so the *same text* runs on both engines
below. It is SELECT-only: a stage may not contain more than one statement, and
comment lines are stripped before that check. The stored text is visible
verbatim via `GET /etl/pipelines/{id}/sql/{stage_name}` and in the Pipelines
panel's ETL tab.

## Engines — honest labelling

`detect_engine()` picks the engine at run time:

| Engine | When | What actually happens |
|---|---|---|
| `pyspark-local` | `pyspark` importable | PySpark local mode runs the SQL |
| `sqlite-compat` | otherwise (this environment) | The same SQL text runs against an in-memory SQLite database seeded from the engagement's projected bronze rows |

The engine is recorded on every run (`EtlRun.engine`) and exposed via
`GET /etl/engine` (`{ engine, spark_available, note }`). **No live Spark
cluster exists in this environment and none is claimed.** The SQLite path is
a faithful execution of the same SQL, not a simulation of results — but it is
not Spark: window functions, Spark-specific functions, and cluster behaviour
are not exercised. Projections only are seeded (ids, statuses, vendors,
amounts, severities); full document text and raw payloads never enter the
in-memory database.

## Real Spark (local mode) — Wave D

Two real bugs the Spark path had, fixed in Wave D (`etl/application/runner.py`):

1. **Empty snapshots crashed seeding.** Bronze tables were seeded with `schema=None`, and
   real Spark raises "can not infer schema from empty data" on an engagement with no rows at
   all — the run failed before any stage ran. Bronze tables are now seeded with explicit
   schemas (`_BRONZE_SCHEMAS`, kept in step with `_BRONZE_TABLES`).
2. **A session that cannot start raised out of the service.** PySpark installed but no Java
   runtime (the usual failure on a fresh machine) used to propagate as an unhandled exception;
   it is now a **failed run** with a clear error ("Spark session could not start: … Spark needs
   a Java runtime (Java 17+) alongside PySpark"), so the service records the failed run and the
   operator sees why.

Proving it on the Mac (no Java runtime and no PySpark exist in this environment, so no real
Spark run happened here — the unit tests below are the honest substitute until the Mac proof
runs):

```bash
brew install openjdk@17
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
apps/api/.venv/bin/pip install "pyspark==3.5.3"
apps/api/.venv/bin/python scripts/prove_spark_etl.py
```

The script exits 2 with install instructions when a precondition is missing, and 0 only when
a real `pyspark-local` run of the `auditmind-medallion` pipeline produces identical stage row
counts, identical gold rows and identical DQ outcomes to `sqlite-compat` from the same
snapshot and SQL. Once PySpark is importable in the API process, `GET /etl/engine` reports
`pyspark-local` and live runs use it.

What is verified here instead: `apps/api/tests/unit/test_phase7_etl_spark.py` drives the
runner's Spark path against `tests/unit/fake_spark.py`, a faithful fake session mirroring the
real PySpark API surface (builder, `createDataFrame` with explicit schemas, `sql`,
`DataFrame`/`Row`) — the Spark path produces identical gold rows to `sqlite-compat`, an empty
snapshot succeeds with zero rows, a session that cannot start is a failed run (not an
exception), and the path fails fast. The fake proves the runner's Spark *path*, not Spark's own
engine; `execute_pipeline(..., spark_session_factory=...)` is the seam the tests use.

## Pipelines, runs, and data quality

- **Definitions** (`etl.pipeline_definitions`): a key unique per engagement, a
  name/description, an optional cron schedule, stages (name, layer, SQL key,
  target table, DQ checks), and source/target dataset keys. `POST /etl/example`
  seeds the built-in `auditmind-medallion` pipeline idempotently (same key →
  same row).
- **Scheduling**: cron expressions with five fields (`*`, `*/n`, lists, ranges,
  `a-b/n`; Sunday as 0 or 7). `next_run_at` is computed at creation/activation;
  there is **no scheduler daemon yet** — a pipeline runs when a user (or a
  future scheduler) calls `POST .../run`. That gap is intentional and stated
  here rather than hidden.
- **Runs** (`etl.pipeline_runs`): one row per run with per-stage results
  (status, row count, duration, error, one sample row) and DQ results, stored
  as JSONB. Stages are fail-fast: the first failed stage (or failed DQ check)
  stops the run and later stages are marked `skipped`.
- **Data-quality checks**: single-row, single-column `SELECT`s with an operator
  (`==`, `!=`, `>`, `>=`, `<`, `<=`) and a threshold. A failed check fails the
  run.
- **Idempotent re-run**: `POST /etl/runs/{id}/rerun` creates a *new* run row
  from the current bronze snapshot; nothing is mutated in place, so history is
  append-only.
- **Lineage**: each successful run writes `etl.lineage_edges`
  (source → target dataset, count). The catalog's `lineage()` endpoint merges
  these edges with the ingestion lineage, so the ETL flow shows up in the
  catalog lineage view.

## API surface (all membership-gated; create/run/rerun need `CAN_AUTHOR_FINDINGS`)

`GET /etl/engine` · `GET /etl/pipelines` · `POST /etl/pipelines` ·
`POST /etl/example` · `GET /etl/pipelines/{id}` ·
`GET /etl/pipelines/{id}/sql/{stage_name}` · `POST /etl/pipelines/{id}/activate` ·
`POST /etl/pipelines/{id}/run` · `GET /etl/runs` · `GET /etl/runs/{id}` ·
`POST /etl/runs/{id}/rerun` · `GET /etl/lineage`

Audit events: `etl.pipeline_created`, `etl.pipeline_activated`,
`etl.pipeline_deactivated`, `etl.run_succeeded`, `etl.run_failed`.

## Running it locally

```bash
# Needs the API running (make dev — requires Docker) or the unit suite:
make test-unit            # apps/api — includes 16 ETL tests in test_phase7_etl.py
                          # plus 7 Spark-path tests in test_phase7_etl_spark.py (fake session)
# In the UI: workspace → Pipelines → ETL — Spark SQL tab → "Seed example
# medallion pipeline" → Run. The run's stage results, DQ outcomes, and the
# stored SQL are shown inline.
```

## What a real cluster needs

1. PySpark installed in the API image (or a separate Spark job service) and
   `detect_engine()` returning `pyspark-local` — or a managed Spark job
   submitted per run (e.g. on a cloud Spark service), with the run row updated asynchronously.
2. A scheduler (Airflow / Azure Data Factory / a managed Spark jobs service) calling
   `POST .../run` on the cron schedule, or the daemon the design above leaves
   unbuilt.
3. Bronze data landed as Delta Lake tables instead of projections from
   Postgres, and gold marts written back to Delta (today the gold aggregates
   are computed live for dashboards by `DashboardService.get_gold_marts()`).
4. The SQL files are already the contract: the same files are what a cluster
   would execute, so moving to a cluster changes the engine, not the pipeline
   definitions.
