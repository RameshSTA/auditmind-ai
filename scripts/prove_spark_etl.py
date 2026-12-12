#!/usr/bin/env python3
"""Prove the ETL medallion pipeline on a *real* local Spark session (Wave D).

Run on the Mac, where Java + PySpark can be installed (this environment has neither, so a
real Spark session cannot start here — the unit tests cover the Spark path against the
faithful fake in ``apps/api/tests/unit/fake_spark.py`` instead). This script runs the
built-in ``auditmind-medallion`` pipeline twice — once on ``pyspark-local``, once on
``sqlite-compat`` — and asserts the two engines produce identical stage row counts, identical
gold rows, and identical DQ outcomes from the same snapshot and the same stored SQL text.

Install (Mac, Apple silicon or Intel — same steps):
  brew install openjdk@17
  export JAVA_HOME=$(/usr/libexec/java_home -v 17)   # or add it to your shell profile
  apps/api/.venv/bin/pip install "pyspark==3.5.3"    # match the pin in docs/engineering/ETL_SPARK.md

Run:
  apps/api/.venv/bin/python scripts/prove_spark_etl.py

Exit code 0 means the real Spark run matched sqlite-compat exactly. Exit code 2 means a
precondition is missing (no Java, no PySpark) — install it and re-run; exit code 1 means the
engines disagreed or the Spark run failed, and the output says how.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "apps" / "api" / "src"))

from auditmind_api.etl.application.runner import detect_engine, execute_pipeline
from auditmind_api.etl.domain.entities import EtlEngine, example_pipeline_definition
from auditmind_api.etl.domain.ports import SourceSnapshot
from auditmind_api.etl.sql import SqlFileStore


def _snapshot() -> SourceSnapshot:
    # The same fixture the unit tests use (tests/unit/test_phase7_etl.py::_snapshot).
    return SourceSnapshot(
        documents=[
            {"id": "d1", "title": "Invoice A.pdf", "status": "parsed"},
            {"id": "d2", "title": "Invoice B.pdf", "status": "parsed"},
            {"id": "d3", "title": "Corrupt.pdf", "status": "failed"},
        ],
        chunks=[
            {"id": "c1", "document_id": "d1", "text_length": 120},
            {"id": "c2", "document_id": "d1", "text_length": 80},
            {"id": "c3", "document_id": "d2", "text_length": 0},
            {"id": "c4", "document_id": "d3", "text_length": 50},
        ],
        transactions=[
            {"id": "t1", "vendor": "meridian", "amount": 2321.70, "txn_date": "2026-11-02"},
            {"id": "t2", "vendor": "meridian", "amount": 2321.70, "txn_date": "2026-11-05"},
            {"id": "t3", "vendor": "acme", "amount": 9999.00, "txn_date": "2026-11-03"},
        ],
        findings=[
            {"id": "f1", "title": "Duplicate payment", "severity": "high", "status": "confirmed"},
            {"id": "f2", "title": "Round dollar", "severity": "medium", "status": "draft"},
            {"id": "f3", "title": "Rejected idea", "severity": "low", "status": "rejected"},
        ],
    )


def _sorted_rows(rows: list[dict[str, object]]) -> list[str]:
    return sorted(str(dict(sorted(row.items()))) for row in rows)


def main() -> int:
    java = shutil.which("java")
    if java is None:
        print("PRECONDITION MISSING: no `java` on PATH.")
        print("  brew install openjdk@17")
        print("  export JAVA_HOME=$(/usr/libexec/java_home -v 17)")
        return 2
    print(f"java: {java}")
    if importlib.util.find_spec("pyspark") is None:
        print("PRECONDITION MISSING: PySpark is not installed in this venv.")
        print('  apps/api/.venv/bin/pip install "pyspark==3.5.3"')
        return 2
    import pyspark

    print(f"pyspark: {pyspark.__version__}")
    print(f"detect_engine: {detect_engine().value}")
    if detect_engine() is not EtlEngine.PYSPARK_LOCAL:
        print("UNEXPECTED: PySpark is importable but detect_engine did not pick it.")
        return 1

    definition = example_pipeline_definition(
        engagement_id="11111111-1111-1111-1111-111111111111",
        created_by="33333333-3333-3333-3333-333333333333",
    )
    snapshot = _snapshot()
    store = SqlFileStore()
    spark = execute_pipeline(definition, snapshot=snapshot, sql_store=store)
    print(f"pyspark-local run: succeeded={spark.succeeded} engine={spark.engine.value}")
    if not spark.succeeded:
        print(f"  error: {spark.error}")
        return 1
    compat = execute_pipeline(
        definition, snapshot=snapshot, sql_store=store, engine=EtlEngine.SQLITE_COMPAT
    )
    print(f"sqlite-compat run: succeeded={compat.succeeded} engine={compat.engine.value}")
    if not compat.succeeded:
        print(f"  error: {compat.error}")
        return 1
    failures: list[str] = []
    spark_by_stage = {s.stage_name: s for s in spark.stage_results}
    compat_by_stage = {s.stage_name: s for s in compat.stage_results}
    for name, compat_stage in compat_by_stage.items():
        spark_stage = spark_by_stage[name]
        print(
            f"  stage {name}: pyspark rows={spark_stage.row_count} "
            f"sqlite rows={compat_stage.row_count}"
        )
        if spark_stage.row_count != compat_stage.row_count:
            failures.append(f"{name}: row count {spark_stage.row_count} != {compat_stage.row_count}")
        if _sorted_rows(spark_stage.sample_rows) != _sorted_rows(compat_stage.sample_rows):
            failures.append(f"{name}: gold/sample rows differ between engines")
    spark_dq = [(d.check_name, d.passed) for d in spark.dq_results]
    compat_dq = [(d.check_name, d.passed) for d in compat.dq_results]
    if spark_dq != compat_dq:
        failures.append(f"DQ outcomes differ: {spark_dq} != {compat_dq}")
    if not all(d.passed for d in spark.dq_results):
        failures.append("a pyspark-local DQ check failed")
    if failures:
        print("FAIL — engines disagree:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("PASS — real pyspark-local run matches sqlite-compat exactly (same gold rows, same DQ).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
