"""The ETL execution engine.

Two engines, one SQL text:

* ``pyspark-local`` — a real local Spark session, used only when the
  ``pyspark`` package is importable in this process. It builds Spark
  DataFrames from the same source snapshot and runs each stage with
  ``spark.sql``. A live cluster is never claimed: this is local mode, and the
  run records the engine that actually executed it.
* ``sqlite-compat`` — the fallback when PySpark is not installed (the case in
  this repo's dev environment and in CI). The same SQL text is executed
  against an in-memory SQLite database seeded with the engagement's projected
  bronze rows. The SQL files are written to the portable subset both engines
  accept, so a stage that passes here is the same query Spark would run —
  but the run is labelled ``sqlite-compat``, never ``pyspark``.

Only ``SELECT`` statements run (``CREATE TABLE ... AS <select>`` is how a
stage materialises); anything else is rejected before execution, so a stored
definition can never smuggle DDL/DML past the runner.

Real-Spark notes (Wave D): bronze tables are seeded with *explicit* schemas
(``_BRONZE_SCHEMAS``) — ``SparkSession.createDataFrame([], schema=None)``
raises on an empty snapshot ("can not infer schema from empty data"), so a
run over an engagement with no rows at all used to fail before any stage ran.
And a Spark session that cannot start at all (PySpark installed but no Java
runtime, the usual failure on a fresh machine) is reported as a *failed run*
with a clear error, never an unhandled exception out of the service — the
service records the failed run and the operator sees why. ``execute_pipeline``
accepts a ``spark_session_factory`` (``(app_name) -> session``) so tests can
drive the Spark path against a faithful fake session (see
``tests/unit/fake_spark.py``) without a JVM; production passes none and gets
the real ``SparkSession.builder`` path.
"""

from __future__ import annotations

import importlib.util
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import structlog

from auditmind_api.etl.domain.entities import (
    DqCheckResult,
    EtlEngine,
    PipelineDefinition,
    PipelineStage,
    StageResult,
    StageStatus,
)
from auditmind_api.etl.domain.ports import SourceSnapshot, SparkSqlStore

logger = structlog.get_logger(__name__)

_SELECT_RE = re.compile(r"^\s*(?:--[^\n]*\n\s*)*SELECT\b", re.IGNORECASE | re.DOTALL)

_OPERATORS: dict[str, object] = {
    "==": lambda a, t: a == t,
    "!=": lambda a, t: a != t,
    ">": lambda a, t: a > t,
    ">=": lambda a, t: a >= t,
    "<": lambda a, t: a < t,
    "<=": lambda a, t: a <= t,
}

_BRONZE_TABLES: tuple[tuple[str, str], ...] = (
    ("bronze_documents", "id TEXT, title TEXT, status TEXT"),
    ("bronze_chunks", "id TEXT, document_id TEXT, text_length INTEGER"),
    ("bronze_transactions", "id TEXT, vendor TEXT, amount REAL, txn_date TEXT"),
    ("bronze_findings", "id TEXT, title TEXT, severity TEXT, status TEXT"),
)

# Explicit Spark types for the bronze tables (name, Spark SQL type). The Spark path seeds
# with these instead of relying on schema inference, so an empty snapshot still builds —
# inference from zero rows is impossible — and a column's type never depends on which rows
# happen to be first. Keep in step with ``_BRONZE_TABLES`` above.
_BRONZE_SCHEMAS: dict[str, list[tuple[str, str]]] = {
    "bronze_documents": [("id", "STRING"), ("title", "STRING"), ("status", "STRING")],
    "bronze_chunks": [
        ("id", "STRING"),
        ("document_id", "STRING"),
        ("text_length", "BIGINT"),
    ],
    "bronze_transactions": [
        ("id", "STRING"),
        ("vendor", "STRING"),
        ("amount", "DOUBLE"),
        ("txn_date", "STRING"),
    ],
    "bronze_findings": [
        ("id", "STRING"),
        ("title", "STRING"),
        ("severity", "STRING"),
        ("status", "STRING"),
    ],
}

_SNAPSHOT_KEYS: tuple[str, ...] = ("documents", "chunks", "transactions", "findings")


@dataclass
class RunOutcome:
    engine: EtlEngine
    stage_results: list[StageResult] = field(default_factory=list)
    dq_results: list[DqCheckResult] = field(default_factory=list)
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.error is None and all(
            s.status == StageStatus.SUCCEEDED for s in self.stage_results
        )


def detect_engine() -> EtlEngine:
    """PySpark local mode when the package is importable, else sqlite-compat."""
    if importlib.util.find_spec("pyspark") is not None:
        return EtlEngine.PYSPARK_LOCAL
    return EtlEngine.SQLITE_COMPAT


def _strip_line_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))


def validate_stage_sql(sql: str) -> None:
    """A stage must be a single SELECT — no DDL, DML, or stacked statements."""
    code = _strip_line_comments(sql).strip()
    if ";" in code.rstrip(";"):
        raise ValueError("Stage SQL must be a single statement (no semicolons).")
    if not _SELECT_RE.match(code):
        raise ValueError("Stage SQL must be a SELECT statement.")


def evaluate_dq(actual: float | None, operator: str, threshold: float) -> bool:
    if actual is None:
        return False
    fn = _OPERATORS.get(operator)
    if fn is None:
        raise ValueError(f"Unknown DQ operator {operator!r}.")
    return bool(fn(actual, threshold))  # type: ignore[operator]


def _seed_sqlite(snapshot: SourceSnapshot) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    for table, ddl in _BRONZE_TABLES:
        conn.execute(f"CREATE TABLE {table} ({ddl})")
    rows: dict[str, list[dict[str, object]]] = {
        "documents": snapshot.documents,
        "chunks": snapshot.chunks,
        "transactions": snapshot.transactions,
        "findings": snapshot.findings,
    }
    for key, table in zip(_SNAPSHOT_KEYS, [t for t, _ in _BRONZE_TABLES], strict=True):
        table_rows = rows[key]
        if not table_rows:
            continue
        columns = list(table_rows[0].keys())
        placeholders = ", ".join("?" for _ in columns)
        conn.executemany(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",  # noqa: S608
            [[row.get(col) for col in columns] for row in table_rows],
        )
    conn.commit()
    return conn


def _run_sqlite_stage(
    conn: sqlite3.Connection, *, stage: PipelineStage, sql: str
) -> tuple[StageResult, list[DqCheckResult]]:
    started = time.monotonic()
    try:
        validate_stage_sql(sql)
        conn.execute(f"CREATE TABLE {stage.target_table} AS {sql}")
        row_count = int(conn.execute(f"SELECT COUNT(*) FROM {stage.target_table}").fetchone()[0])  # noqa: S608
        sample = [
            dict(row)
            for row in conn.execute(f"SELECT * FROM {stage.target_table} LIMIT 5").fetchall()  # noqa: S608
        ]
    except (sqlite3.Error, ValueError) as exc:
        return StageResult(
            stage_name=stage.name,
            target_table=stage.target_table,
            status=StageStatus.FAILED,
            row_count=None,
            duration_ms=int((time.monotonic() - started) * 1000),
            error=str(exc),
        ), []
    duration_ms = int((time.monotonic() - started) * 1000)
    stage_result = StageResult(
        stage_name=stage.name,
        target_table=stage.target_table,
        status=StageStatus.SUCCEEDED,
        row_count=row_count,
        duration_ms=duration_ms,
        sample_rows=sample,
    )
    dq_results: list[DqCheckResult] = []
    for check in stage.dq_checks:
        check_started = time.monotonic()
        try:
            validate_stage_sql(check.sql)
            value = conn.execute(check.sql).fetchone()
            actual = float(value[0]) if value is not None and value[0] is not None else None
            dq_results.append(
                DqCheckResult(
                    check_name=check.name,
                    stage_name=stage.name,
                    passed=evaluate_dq(actual, check.operator, check.threshold),
                    actual=actual,
                    threshold=check.threshold,
                    operator=check.operator,
                )
            )
        except (sqlite3.Error, ValueError) as exc:
            dq_results.append(
                DqCheckResult(
                    check_name=check.name,
                    stage_name=stage.name,
                    passed=False,
                    actual=None,
                    threshold=check.threshold,
                    operator=check.operator,
                    error=str(exc),
                )
            )
        _ = check_started
    return stage_result, dq_results


def _run_pyspark_stage(
    spark: object, *, stage: PipelineStage, sql: str
) -> tuple[StageResult, list[DqCheckResult]]:
    """Runs one stage against a live local Spark session.

    Kept deliberately small and typed as ``object``/``Any`` at the boundary:
    PySpark is an optional dependency (not installed in this repo), so the
    module must import cleanly without it. Every call goes through
    ``getattr`` on the session object; if Spark itself raises, the stage
    fails with Spark's own error — the same failure shape as the compat path.
    """
    import time as _time

    started = _time.monotonic()
    try:
        validate_stage_sql(sql)
        create_view = cast(Any, spark).sql
        df = create_view(sql)
        df.createOrReplaceTempView(stage.target_table)
        row_count = int(df.count())
        sample = [dict(row.asDict()) for row in df.limit(5).collect()]
    except Exception as exc:  # Spark raises its own exception types here.
        return StageResult(
            stage_name=stage.name,
            target_table=stage.target_table,
            status=StageStatus.FAILED,
            row_count=None,
            duration_ms=int((_time.monotonic() - started) * 1000),
            error=str(exc),
        ), []
    duration_ms = int((_time.monotonic() - started) * 1000)
    stage_result = StageResult(
        stage_name=stage.name,
        target_table=stage.target_table,
        status=StageStatus.SUCCEEDED,
        row_count=row_count,
        duration_ms=duration_ms,
        sample_rows=sample,
    )
    dq_results: list[DqCheckResult] = []
    for check in stage.dq_checks:
        try:
            validate_stage_sql(check.sql)
            value = create_view(check.sql).collect()[0][0]
            actual = float(value) if value is not None else None
            dq_results.append(
                DqCheckResult(
                    check_name=check.name,
                    stage_name=stage.name,
                    passed=evaluate_dq(actual, check.operator, check.threshold),
                    actual=actual,
                    threshold=check.threshold,
                    operator=check.operator,
                )
            )
        except Exception as exc:
            dq_results.append(
                DqCheckResult(
                    check_name=check.name,
                    stage_name=stage.name,
                    passed=False,
                    actual=None,
                    threshold=check.threshold,
                    operator=check.operator,
                    error=str(exc),
                )
            )
    return stage_result, dq_results


def execute_pipeline(
    definition: PipelineDefinition,
    *,
    snapshot: SourceSnapshot,
    sql_store: SparkSqlStore,
    engine: EtlEngine | None = None,
    spark_session_factory: Callable[[str], object] | None = None,
) -> RunOutcome:
    """Executes every stage in order. Fail-fast: the first failed stage (or a
    failed DQ check) stops the run and marks it failed; later stages are
    recorded as skipped, never silently unrun. Re-running is idempotent by
    construction — each execution builds a fresh engine session from the
    current bronze snapshot, so a re-run recomputes rather than appending.

    ``spark_session_factory`` is the test/embedding seam for the Spark path: a callable taking
    the Spark app name and returning a session object with the ``SparkSession`` surface the
    runner uses (``createDataFrame``, ``sql``, ``stop``). When ``None`` the real
    ``pyspark.sql.SparkSession.builder`` path runs. A session that cannot start — PySpark
    installed but no Java runtime, or a factory that raises — is a *failed run* with a clear
    error, not an exception out of this function.
    """
    chosen = engine if engine is not None else detect_engine()
    if chosen is EtlEngine.PYSPARK_LOCAL:
        app_name = f"auditmind-etl-{definition.key}"
        try:
            if spark_session_factory is not None:
                spark = spark_session_factory(app_name)
            else:
                from importlib import import_module

                pyspark_sql = import_module("pyspark.sql")
                spark = (
                    pyspark_sql.SparkSession.builder.master("local[*]")
                    .appName(app_name)
                    .getOrCreate()
                )
        except Exception as exc:
            return RunOutcome(
                engine=EtlEngine.PYSPARK_LOCAL,
                error=(
                    f"Spark session could not start: {exc}. Spark needs a Java "
                    "runtime (Java 17+) alongside PySpark — see "
                    "docs/engineering/ETL_SPARK.md."
                ),
            )
        try:
            _seed_pyspark_views(spark, snapshot)
            return _execute_with(
                spark, definition, sql_store, _run_pyspark_stage, EtlEngine.PYSPARK_LOCAL
            )
        except Exception as exc:
            return RunOutcome(
                engine=EtlEngine.PYSPARK_LOCAL,
                error=f"Spark run failed before any stage completed: {exc}",
            )
        finally:
            try:
                cast(Any, spark).stop()
            except Exception:
                logger.debug("spark_stop_failed", exc_info=True)
    conn = _seed_sqlite(snapshot)
    try:
        return _execute_with(
            conn, definition, sql_store, _run_sqlite_stage, EtlEngine.SQLITE_COMPAT
        )
    finally:
        conn.close()


def _spark_schema(table: str) -> object:
    """The explicit schema for a bronze table: a real Spark ``StructType`` when PySpark is
    importable, else the plain ``(name, Spark-type)`` list the faithful fake session in
    ``tests/unit/fake_spark.py`` understands. Either way the schema never depends on the
    snapshot's rows."""
    columns = _BRONZE_SCHEMAS[table]
    try:
        from pyspark.sql.types import (  # type: ignore[import-not-found]
            DoubleType,
            LongType,
            StringType,
            StructField,
            StructType,
        )
    except ImportError:
        return columns
    type_map = {"STRING": StringType(), "BIGINT": LongType(), "DOUBLE": DoubleType()}
    return StructType([StructField(name, type_map[spark_type]) for name, spark_type in columns])


def _seed_pyspark_views(spark: object, snapshot: SourceSnapshot) -> None:
    create_df = cast(Any, spark).createDataFrame
    rows: dict[str, list[dict[str, object]]] = {
        "bronze_documents": snapshot.documents,
        "bronze_chunks": snapshot.chunks,
        "bronze_transactions": snapshot.transactions,
        "bronze_findings": snapshot.findings,
    }
    for table, table_rows in rows.items():
        df = create_df(table_rows, schema=_spark_schema(table))
        df.createOrReplaceTempView(table)


def _execute_with(
    session: object,
    definition: PipelineDefinition,
    sql_store: SparkSqlStore,
    run_stage: object,
    engine: EtlEngine,
) -> RunOutcome:
    outcome = RunOutcome(engine=engine)
    for index, stage in enumerate(definition.stages):
        try:
            sql = sql_store.load_sql(stage.sql_key)
        except Exception as exc:
            outcome.stage_results.append(
                StageResult(
                    stage_name=stage.name,
                    target_table=stage.target_table,
                    status=StageStatus.FAILED,
                    row_count=None,
                    duration_ms=0,
                    error=str(exc),
                )
            )
            outcome.error = f"Stage {stage.name!r} could not load its SQL: {exc}"
            _mark_skipped(outcome, definition.stages[index + 1 :])
            return outcome
        result, dq_results = run_stage(session, stage=stage, sql=sql)  # type: ignore[operator]
        outcome.stage_results.append(result)
        outcome.dq_results.extend(dq_results)
        if result.status is StageStatus.FAILED:
            outcome.error = f"Stage {stage.name!r} failed: {result.error}"
            _mark_skipped(outcome, definition.stages[index + 1 :])
            return outcome
        failed_dq = [d for d in dq_results if not d.passed]
        if failed_dq:
            names = ", ".join(d.check_name for d in failed_dq)
            outcome.error = f"Stage {stage.name!r} failed data-quality check(s): {names}"
            _mark_skipped(outcome, definition.stages[index + 1 :])
            return outcome
    return outcome


def _mark_skipped(outcome: RunOutcome, stages: list[PipelineStage]) -> None:
    for stage in stages:
        outcome.stage_results.append(
            StageResult(
                stage_name=stage.name,
                target_table=stage.target_table,
                status=StageStatus.SKIPPED,
                row_count=None,
                duration_ms=0,
            )
        )


def utcnow() -> datetime:
    return datetime.now(UTC)
