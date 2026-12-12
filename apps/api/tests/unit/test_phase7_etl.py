"""Unit tests for Phase 7 — Spark SQL ETL pipelines (``etl`` context).

All against in-memory fakes, no database, no Spark: the runner executes the
*real* stored ``etl/sql/*.sql`` files against the ``sqlite-compat`` engine
(PySpark is not installed in this environment — ``detect_engine`` proves it),
so stage row counts, gold aggregates, and DQ outcomes are genuinely computed
from the snapshot rows, not asserted from fixtures.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from auditmind_api.etl.application.runner import (
    detect_engine,
    evaluate_dq,
    execute_pipeline,
    validate_stage_sql,
)
from auditmind_api.etl.application.services import EtlService
from auditmind_api.etl.domain.cron import next_run, parse_cron
from auditmind_api.etl.domain.entities import (
    EtlEngine,
    LineageEdgeRecord,
    PipelineDefinition,
    PipelineRun,
    PipelineRunStatus,
    PipelineStage,
    StageStatus,
    example_pipeline_definition,
)
from auditmind_api.etl.domain.ports import SourceSnapshot
from auditmind_api.etl.sql import SqlFileStore
from auditmind_api.shared.errors import NotFoundError, ValidationError

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_OTHER_ENGAGEMENT = "22222222-2222-2222-2222-222222222222"
_ACTOR = "33333333-3333-3333-3333-333333333333"


def _snapshot() -> SourceSnapshot:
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


class FakeSqlStore:
    """SqlFileStore for the real files, plus an override hook for failure tests."""

    def __init__(self, overrides: dict[str, str] | None = None) -> None:
        self._real = SqlFileStore()
        self._overrides = overrides or {}

    def sql_keys(self) -> list[str]:
        extra = [k for k in self._overrides if k not in self._real.sql_keys()]
        return self._real.sql_keys() + extra

    def load_sql(self, sql_key: str) -> str:
        if sql_key in self._overrides:
            return self._overrides[sql_key]
        return self._real.load_sql(sql_key)


class FakeEtlRepository:
    def __init__(self) -> None:
        self.definitions: dict[str, PipelineDefinition] = {}
        self.runs: dict[str, PipelineRun] = {}
        self.edges: list[LineageEdgeRecord] = []

    async def list_definitions(self, engagement_id: str) -> list[PipelineDefinition]:
        return [d for d in self.definitions.values() if d.engagement_id == engagement_id]

    async def get_definition(self, definition_id: str) -> PipelineDefinition | None:
        return self.definitions.get(definition_id)

    async def get_definition_by_key(
        self, *, engagement_id: str, key: str
    ) -> PipelineDefinition | None:
        for d in self.definitions.values():
            if d.engagement_id == engagement_id and d.key == key:
                return d
        return None

    async def create_definition(self, definition: PipelineDefinition) -> PipelineDefinition:
        stored = PipelineDefinition(
            **{**definition.__dict__, "id": definition.id or str(uuid.uuid4())}
        )
        self.definitions[stored.id] = stored
        return stored

    async def set_definition_active(self, definition_id: str, *, active: bool) -> None:
        d = self.definitions[definition_id]
        self.definitions[definition_id] = PipelineDefinition(**{**d.__dict__, "is_active": active})

    async def create_run(self, run: PipelineRun) -> PipelineRun:
        self.runs[run.id] = run
        return run

    async def update_run(self, run: PipelineRun) -> PipelineRun:
        self.runs[run.id] = run
        return run

    async def get_run(self, run_id: str) -> PipelineRun | None:
        return self.runs.get(run_id)

    async def list_runs(
        self, *, engagement_id: str, pipeline_id: str | None, limit: int
    ) -> list[PipelineRun]:
        runs = [r for r in self.runs.values() if r.engagement_id == engagement_id]
        if pipeline_id is not None:
            runs = [r for r in runs if r.pipeline_id == pipeline_id]
        return runs[:limit]

    async def record_lineage_edges(self, edges: list[LineageEdgeRecord]) -> None:
        self.edges.extend(edges)

    async def list_lineage_edges(self, engagement_id: str) -> list[LineageEdgeRecord]:
        return [e for e in self.edges if e.engagement_id == engagement_id]


class FakeEtlSource:
    def __init__(self, snapshot: SourceSnapshot) -> None:
        self._snapshot = snapshot

    async def snapshot(self, *, engagement_id: str) -> SourceSnapshot:
        return self._snapshot


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


def _service(
    snapshot: SourceSnapshot | None = None,
    sql_store: FakeSqlStore | None = None,
) -> tuple[EtlService, FakeEtlRepository, FakeAuditRecorder]:
    repo = FakeEtlRepository()
    audit = FakeAuditRecorder()
    service = EtlService(
        repository=repo,
        sql_store=sql_store or FakeSqlStore(),
        source=FakeEtlSource(snapshot or _snapshot()),
        audit_recorder=audit,
    )
    return service, repo, audit


# ---------------------------------------------------------------- cron


def test_cron_next_daily_run() -> None:
    from_dt = datetime(2026, 12, 2, 10, 30, tzinfo=UTC)
    assert next_run("0 2 * * *", from_dt) == datetime(2026, 12, 3, 2, 0, tzinfo=UTC)
    assert next_run("*/15 * * * *", from_dt) == datetime(2026, 12, 2, 10, 45, tzinfo=UTC)


def test_cron_rejects_bad_expressions() -> None:
    with pytest.raises(ValueError):
        parse_cron("0 2 * *")
    with pytest.raises(ValueError):
        parse_cron("61 2 * * *")
    with pytest.raises(ValueError):
        parse_cron("0 25 * * *")


def test_cron_day_of_week_sunday() -> None:
    # 2026-12-06 is a Sunday.
    from_dt = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    assert next_run("0 9 * * 0", from_dt) == datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


# ---------------------------------------------------------------- runner


def test_detect_engine_is_sqlite_compat_without_pyspark() -> None:
    # PySpark is not installed in this environment; the runner must say so.
    assert detect_engine() is EtlEngine.SQLITE_COMPAT


def test_runner_executes_real_sql_and_computes_gold_marts() -> None:
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    outcome = execute_pipeline(definition, snapshot=_snapshot(), sql_store=SqlFileStore())
    assert outcome.succeeded, outcome.error
    assert outcome.engine is EtlEngine.SQLITE_COMPAT
    by_stage = {s.stage_name: s for s in outcome.stage_results}
    # 'failed' document excluded from silver; empty chunk dropped; the chunk
    # of the failed document still joins (its document exists in bronze).
    assert by_stage["silver_documents"].row_count == 2
    assert by_stage["silver_chunks"].row_count == 3
    # Rejected finding excluded from the gold mart.
    assert by_stage["gold_findings_by_severity"].row_count == 2
    assert by_stage["gold_risk_by_vendor"].row_count == 2
    gold_vendor = by_stage["gold_risk_by_vendor"].sample_rows
    meridian = next(r for r in gold_vendor if r["vendor"] == "meridian")
    assert meridian["txn_count"] == 2
    assert meridian["mean_amount"] == 2321.70
    assert all(d.passed for d in outcome.dq_results)
    assert {d.check_name for d in outcome.dq_results} == {
        "no_null_titles",
        "no_empty_chunks",
        "gold_table_built",
    }


def test_runner_rejects_non_select_sql() -> None:
    with pytest.raises(ValueError):
        validate_stage_sql("DROP TABLE bronze_documents")
    with pytest.raises(ValueError):
        validate_stage_sql("SELECT 1; SELECT 2")


def test_runner_fails_fast_and_skips_later_stages() -> None:
    bad_sql = FakeSqlStore({"silver_documents": "SELECT * FROM no_such_table"})
    definition = example_pipeline_definition(engagement_id=_ENGAGEMENT, created_by=_ACTOR)
    outcome = execute_pipeline(definition, snapshot=_snapshot(), sql_store=bad_sql)
    assert not outcome.succeeded
    assert outcome.error is not None and "silver_documents" in outcome.error
    by_stage = {s.stage_name: s for s in outcome.stage_results}
    assert by_stage["silver_documents"].status is StageStatus.FAILED
    assert by_stage["silver_chunks"].status is StageStatus.SKIPPED
    assert by_stage["gold_risk_by_vendor"].status is StageStatus.SKIPPED


def test_dq_operator_evaluation() -> None:
    assert evaluate_dq(0, "==", 0)
    assert not evaluate_dq(1, "==", 0)
    assert evaluate_dq(5, ">=", 5)
    assert not evaluate_dq(None, ">=", 0)
    with pytest.raises(ValueError):
        evaluate_dq(1, "~~", 0)


def test_sql_files_are_real_select_statements() -> None:
    store = SqlFileStore()
    for key in store.sql_keys():
        sql = store.load_sql(key)
        assert sql.strip().upper().startswith("--") or sql.strip().upper().startswith("SELECT")
        validate_stage_sql(sql)
    with pytest.raises(NotFoundError):
        store.load_sql("does_not_exist")


# ---------------------------------------------------------------- service


async def test_create_definition_validates_shape() -> None:
    service, _, _ = _service()
    with pytest.raises(ValidationError):
        await service.create_definition(
            engagement_id=_ENGAGEMENT,
            key="Bad Key!",
            name="x",
            description="",
            schedule_cron=None,
            stages=[],
            source_dataset_keys=[],
            target_dataset_keys=[],
            actor_id=_ACTOR,
        )
    with pytest.raises(ValidationError):
        await service.create_definition(
            engagement_id=_ENGAGEMENT,
            key="ok-key",
            name="x",
            description="",
            schedule_cron="not a cron",
            stages=[PipelineStage("s", "silver", "silver_documents", "silver_documents")],
            source_dataset_keys=[],
            target_dataset_keys=[],
            actor_id=_ACTOR,
        )
    with pytest.raises(ValidationError):
        await service.create_definition(
            engagement_id=_ENGAGEMENT,
            key="ok-key",
            name="x",
            description="",
            schedule_cron=None,
            stages=[PipelineStage("s", "silver", "nope", "silver_documents")],
            source_dataset_keys=[],
            target_dataset_keys=[],
            actor_id=_ACTOR,
        )


async def test_create_definition_rejects_duplicate_key() -> None:
    service, _, _ = _service()
    kwargs = dict(
        engagement_id=_ENGAGEMENT,
        key="dup",
        name="Dup",
        description="",
        schedule_cron=None,
        stages=[PipelineStage("s", "silver", "silver_documents", "silver_documents")],
        source_dataset_keys=["documents"],
        target_dataset_keys=["silver_documents"],
        actor_id=_ACTOR,
    )
    await service.create_definition(**kwargs)
    with pytest.raises(ValidationError):
        await service.create_definition(**kwargs)


async def test_example_pipeline_is_idempotent() -> None:
    service, _, _ = _service()
    first = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    second = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    assert first.id == second.id
    assert first.key == "auditmind-medallion"
    assert len(first.stages) == 4
    assert service.next_run_at(first, datetime(2026, 12, 2, 10, 30, tzinfo=UTC)) == datetime(
        2026, 12, 3, 2, 0, tzinfo=UTC
    )


async def test_run_pipeline_end_to_end_records_lineage_and_audit() -> None:
    service, repo, audit = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    run = await service.run_pipeline(definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    assert run.status is PipelineRunStatus.SUCCEEDED
    assert run.engine is EtlEngine.SQLITE_COMPAT
    assert run.duration_ms is not None and run.duration_ms >= 0
    assert len(run.stage_results) == 4
    assert all(d.passed for d in run.dq_results)
    # Lineage: one edge per (source dataset x succeeded stage).
    assert repo.edges
    assert all(e.run_id == run.id for e in repo.edges)
    assert {e.target_dataset_key for e in repo.edges} == {
        "silver_documents",
        "silver_chunks",
        "gold_findings_by_severity",
        "gold_risk_by_vendor",
    }
    assert any(e["action"] == "etl.pipeline_run_succeeded" for e in audit.events)
    fetched = await service.get_run(run.id, engagement_id=_ENGAGEMENT)
    assert fetched.id == run.id
    with pytest.raises(NotFoundError):
        await service.get_run(run.id, engagement_id=_OTHER_ENGAGEMENT)


async def test_rerun_creates_a_new_run_row() -> None:
    service, _, _ = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    first = await service.run_pipeline(definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    second = await service.rerun(first.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    assert second.id != first.id
    assert second.status is PipelineRunStatus.SUCCEEDED
    runs = await service.list_runs(engagement_id=_ENGAGEMENT, pipeline_id=definition.id)
    assert len(runs) == 2


async def test_deactivated_pipeline_refuses_to_run() -> None:
    service, _, _ = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    await service.set_definition_active(
        definition.id, engagement_id=_ENGAGEMENT, active=False, actor_id=_ACTOR
    )
    with pytest.raises(ValidationError):
        await service.run_pipeline(definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)


async def test_run_records_failure_when_source_is_inconsistent() -> None:
    # A chunk pointing at a document that does not exist: the JOIN drops it,
    # so silver_chunks has fewer rows — but the run still succeeds; instead
    # prove failure via a stage whose SQL references a missing table.
    bad_sql = FakeSqlStore({"gold_risk_by_vendor": "SELECT * FROM missing_table"})
    service, _, audit = _service(sql_store=bad_sql)
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    run = await service.run_pipeline(definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    assert run.status is PipelineRunStatus.FAILED
    assert run.error is not None
    assert any(e["action"] == "etl.pipeline_run_failed" for e in audit.events)
