"""ETL domain entities.

Pure data — no SQL, no HTTP, no engine imports. A pipeline definition is the
durable, user-visible object; a run is one execution of it, with per-stage
results and data-quality outcomes recorded on the run itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TABLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class EtlEngine(str, Enum):
    """Which engine actually executed a run.

    ``PYSPARK_LOCAL`` is a real local Spark session (``pyspark`` installed);
    ``SQLITE_COMPAT`` is the honest fallback used when no Spark is available:
    the *same* Spark SQL text is executed against an in-memory SQLite database
    holding the engagement's projected bronze rows. The SQL files are written
    to the portable subset both engines accept, and the engine is recorded on
    every run — a run never claims a live cluster executed it.
    """

    PYSPARK_LOCAL = "pyspark-local"
    SQLITE_COMPAT = "sqlite-compat"


class PipelineRunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class StageStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class DqCheck:
    """One data-quality assertion over a stage's output table.

    ``sql`` must be a single-row, single-column SELECT returning a number
    (e.g. ``SELECT COUNT(*) FROM silver_documents WHERE title IS NULL``).
    The check passes when ``operator(actual, threshold)`` holds.
    """

    name: str
    sql: str
    operator: str  # one of "==", "!=", ">", ">=", "<", "<="
    threshold: float


@dataclass(frozen=True)
class PipelineStage:
    """One medallion step: ``sql_key`` names a stored Spark SQL file, and the
    stage materialises its result as ``target_table``."""

    name: str
    kind: str  # "bronze" | "silver" | "gold"
    sql_key: str
    target_table: str
    dq_checks: list[DqCheck] = field(default_factory=list)


@dataclass(frozen=True)
class PipelineDefinition:
    id: str
    engagement_id: str
    key: str
    name: str
    description: str
    schedule_cron: str | None
    stages: list[PipelineStage]
    source_dataset_keys: list[str]
    target_dataset_keys: list[str]
    is_active: bool = True
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def next_run_at(self, from_dt: datetime) -> datetime | None:
        """Next scheduled run after ``from_dt``, or None if unscheduled."""
        if not self.schedule_cron:
            return None
        from auditmind_api.etl.domain.cron import next_run

        return next_run(self.schedule_cron, from_dt)


@dataclass(frozen=True)
class StageResult:
    stage_name: str
    target_table: str
    status: StageStatus
    row_count: int | None
    duration_ms: int
    error: str | None = None
    sample_rows: list[dict[str, object]] = field(default_factory=list)


@dataclass(frozen=True)
class DqCheckResult:
    check_name: str
    stage_name: str
    passed: bool
    actual: float | None
    threshold: float
    operator: str
    error: str | None = None


@dataclass(frozen=True)
class PipelineRun:
    id: str
    pipeline_id: str
    engagement_id: str
    status: PipelineRunStatus
    engine: EtlEngine
    stage_results: list[StageResult] = field(default_factory=list)
    dq_results: list[DqCheckResult] = field(default_factory=list)
    error: str | None = None
    triggered_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def duration_ms(self) -> int | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return int((self.finished_at - self.started_at).total_seconds() * 1000)


@dataclass(frozen=True)
class LineageEdgeRecord:
    """One pipeline-produced lineage edge, persisted so the catalog graph can
    show it. ``count`` is the real row count the stage materialised."""

    id: str
    engagement_id: str
    pipeline_id: str
    run_id: str
    source_dataset_key: str
    target_dataset_key: str
    label: str
    count: int
    created_at: datetime | None = None


def is_valid_key(key: str) -> bool:
    return bool(_KEY_RE.match(key))


def is_valid_table_name(name: str) -> bool:
    return bool(_TABLE_RE.match(name))


def example_pipeline_definition(*, engagement_id: str, created_by: str) -> PipelineDefinition:
    """The built-in example pipeline: AuditMind's own data, medallion style.

    documents/chunks/transactions/findings are the bronze sources (projected
    into the engine's bronze tables); silver stages clean and join them; gold
    stages aggregate them into the marts the analytics dashboards read.
    """
    return PipelineDefinition(
        id="",
        engagement_id=engagement_id,
        key="auditmind-medallion",
        name="AuditMind medallion (documents → findings)",
        description=(
            "Bronze → silver → gold over this engagement's own evidence: "
            "clean documents and chunks, then findings-by-severity and "
            "risk-by-vendor gold marts."
        ),
        schedule_cron="0 2 * * *",
        stages=[
            PipelineStage(
                name="silver_documents",
                kind="silver",
                sql_key="silver_documents",
                target_table="silver_documents",
                dq_checks=[
                    DqCheck(
                        name="no_null_titles",
                        sql="SELECT COUNT(*) FROM silver_documents WHERE title IS NULL",
                        operator="==",
                        threshold=0,
                    ),
                ],
            ),
            PipelineStage(
                name="silver_chunks",
                kind="silver",
                sql_key="silver_chunks",
                target_table="silver_chunks",
                dq_checks=[
                    DqCheck(
                        name="no_empty_chunks",
                        sql="SELECT COUNT(*) FROM silver_chunks WHERE text_length <= 0",
                        operator="==",
                        threshold=0,
                    ),
                ],
            ),
            PipelineStage(
                name="gold_findings_by_severity",
                kind="gold",
                sql_key="gold_findings_by_severity",
                target_table="gold_findings_by_severity",
                dq_checks=[
                    DqCheck(
                        name="gold_table_built",
                        sql="SELECT COUNT(*) FROM gold_findings_by_severity",
                        operator=">=",
                        threshold=0,
                    ),
                ],
            ),
            PipelineStage(
                name="gold_risk_by_vendor",
                kind="gold",
                sql_key="gold_risk_by_vendor",
                target_table="gold_risk_by_vendor",
                dq_checks=[
                    DqCheck(
                        name="gold_table_built",
                        sql="SELECT COUNT(*) FROM gold_risk_by_vendor",
                        operator=">=",
                        threshold=0,
                    ),
                ],
            ),
        ],
        source_dataset_keys=["documents", "transactions", "findings"],
        target_dataset_keys=[
            "silver_documents",
            "silver_chunks",
            "gold_findings_by_severity",
            "gold_risk_by_vendor",
        ],
        created_by=created_by,
    )
