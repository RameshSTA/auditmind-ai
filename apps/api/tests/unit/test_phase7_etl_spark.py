"""Unit tests for the ETL Spark path (Wave D) — the ``pyspark-local`` engine.

No Java runtime exists in this environment and PySpark is not installed, so a real Spark
session cannot start here (``detect_engine`` proves it — see ``test_phase7_etl.py``). These
tests drive the runner's Spark path against ``fake_spark.FakeSparkSession``, a faithful fake
that mirrors the real PySpark API surface (builder, ``createDataFrame`` with explicit schemas,
``sql``, ``DataFrame``/``Row``) and executes the *same stored SQL text* against SQLite. What
they prove: the Spark path seeds, materialises, DQ-checks and fails fast exactly like the
``sqlite-compat`` path, with identical gold rows. What they do not prove: Spark's own engine
— that is proved on the Mac with ``scripts/prove_spark_etl.py`` (see
``docs/engineering/ETL_SPARK.md``).
"""

from __future__ import annotations

import pytest

from auditmind_api.etl.application.runner import execute_pipeline
from auditmind_api.etl.domain.entities import (
    EtlEngine,
    StageStatus,
    example_pipeline_definition,
)
from auditmind_api.etl.domain.ports import SourceSnapshot
from auditmind_api.etl.sql import SqlFileStore
from tests.unit.fake_spark import FakeSparkSession, fake_spark_session_factory
from tests.unit.test_phase7_etl import FakeSqlStore, _snapshot

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_ACTOR = "33333333-3333-3333-3333-333333333333"


def _sorted_rows(rows: list[dict[str, object]]) -> list[str]:
    return sorted(str(dict(sorted(row.items()))) for row in rows)


def test_fake_spark_pipeline_produces_same_gold_rows_as_sqlite_compat() -> None:
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    snapshot = _snapshot()
    store = SqlFileStore()
    compat = execute_pipeline(definition, snapshot=snapshot, sql_store=store)
    assert compat.succeeded, compat.error
    assert compat.engine is EtlEngine.SQLITE_COMPAT
    spark = execute_pipeline(
        definition,
        snapshot=snapshot,
        sql_store=store,
        engine=EtlEngine.PYSPARK_LOCAL,
        spark_session_factory=fake_spark_session_factory,
    )
    assert spark.succeeded, spark.error
    assert spark.engine is EtlEngine.PYSPARK_LOCAL
    compat_by_stage = {s.stage_name: s for s in compat.stage_results}
    spark_by_stage = {s.stage_name: s for s in spark.stage_results}
    assert set(spark_by_stage) == set(compat_by_stage)
    for name, compat_stage in compat_by_stage.items():
        spark_stage = spark_by_stage[name]
        assert spark_stage.status is StageStatus.SUCCEEDED
        assert spark_stage.row_count == compat_stage.row_count, name
        # The gold marts have 2 rows each, so the 5-row samples are the full tables.
        assert _sorted_rows(spark_stage.sample_rows) == _sorted_rows(compat_stage.sample_rows), name
    assert [(d.check_name, d.passed) for d in spark.dq_results] == [
        (d.check_name, d.passed) for d in compat.dq_results
    ]
    assert all(d.passed for d in spark.dq_results)


def test_fake_spark_empty_snapshot_succeeds_with_zero_rows() -> None:
    # The bug Wave D fixed: seeding an empty snapshot with no explicit schema made real
    # Spark raise "can not infer schema from empty data" before any stage ran.
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    empty = SourceSnapshot(documents=[], chunks=[], transactions=[], findings=[])
    for engine, factory in (
        (EtlEngine.SQLITE_COMPAT, None),
        (EtlEngine.PYSPARK_LOCAL, fake_spark_session_factory),
    ):
        outcome = execute_pipeline(
            definition,
            snapshot=empty,
            sql_store=SqlFileStore(),
            engine=engine,
            spark_session_factory=factory,
        )
        assert outcome.succeeded, outcome.error
        assert outcome.engine is engine
        assert all(s.row_count == 0 for s in outcome.stage_results)
        assert all(d.passed for d in outcome.dq_results)


def test_fake_spark_mirrors_real_api_surface() -> None:
    session = FakeSparkSession.builder.master("local[*]").appName("test").getOrCreate()
    assert session.master == "local[*]"
    assert session.app_name == "test"
    # Empty data with no schema raises, like real Spark.
    with pytest.raises(ValueError, match="can not infer schema from empty data"):
        session.createDataFrame([], schema=None)
    # Row access mirrors the real Row API.
    df = session.createDataFrame(
        [{"id": "d1", "title": "A"}, {"id": "d2", "title": "B"}],
        schema=[("id", "STRING"), ("title", "STRING")],
    )
    df.createOrReplaceTempView("bronze_documents")
    rows = session.sql("SELECT id, title FROM bronze_documents ORDER BY id").collect()
    assert [row.asDict() for row in rows] == [
        {"id": "d1", "title": "A"},
        {"id": "d2", "title": "B"},
    ]
    assert rows[0]["id"] == "d1"
    assert rows[0][1] == "A"
    assert rows[0].id == "d1"
    assert session.sql("SELECT COUNT(*) FROM bronze_documents").collect()[0][0] == 2
    session.stop()
    with pytest.raises(RuntimeError, match="stopped"):
        session.sql("SELECT 1")


def test_spark_session_start_failure_is_a_failed_run_not_an_exception() -> None:
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)

    def _broken_factory(app_name: str) -> FakeSparkSession:
        raise RuntimeError("No Java runtime found (JVM missing)")

    outcome = execute_pipeline(
        definition,
        snapshot=_snapshot(),
        sql_store=SqlFileStore(),
        engine=EtlEngine.PYSPARK_LOCAL,
        spark_session_factory=_broken_factory,
    )
    assert not outcome.succeeded
    assert outcome.engine is EtlEngine.PYSPARK_LOCAL
    assert outcome.error is not None
    assert "Spark session could not start" in outcome.error
    assert "Java" in outcome.error


def test_pyspark_local_without_pyspark_installed_fails_closed() -> None:
    # No factory and no pyspark package: the import fails — that must be a failed run with
    # a clear error, not an ImportError out of the service.
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    outcome = execute_pipeline(
        definition,
        snapshot=_snapshot(),
        sql_store=SqlFileStore(),
        engine=EtlEngine.PYSPARK_LOCAL,
    )
    assert not outcome.succeeded
    assert outcome.engine is EtlEngine.PYSPARK_LOCAL
    assert outcome.error is not None and "Spark session could not start" in outcome.error


def test_spark_factory_receives_the_pipeline_app_name() -> None:
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    seen: list[str] = []

    def _recording_factory(app_name: str) -> FakeSparkSession:
        seen.append(app_name)
        return fake_spark_session_factory(app_name)

    outcome = execute_pipeline(
        definition,
        snapshot=_snapshot(),
        sql_store=SqlFileStore(),
        engine=EtlEngine.PYSPARK_LOCAL,
        spark_session_factory=_recording_factory,
    )
    assert outcome.succeeded, outcome.error
    assert seen == ["auditmind-etl-auditmind-medallion"]


def test_spark_path_fails_fast_and_skips_later_stages() -> None:
    bad_sql = FakeSqlStore({"silver_documents": "SELECT * FROM no_such_table"})
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    outcome = execute_pipeline(
        definition,
        snapshot=_snapshot(),
        sql_store=bad_sql,
        engine=EtlEngine.PYSPARK_LOCAL,
        spark_session_factory=fake_spark_session_factory,
    )
    assert not outcome.succeeded
    assert outcome.error is not None and "silver_documents" in outcome.error
    by_stage = {s.stage_name: s for s in outcome.stage_results}
    assert by_stage["silver_documents"].status is StageStatus.FAILED
    assert by_stage["silver_chunks"].status is StageStatus.SKIPPED
    assert by_stage["gold_risk_by_vendor"].status is StageStatus.SKIPPED
