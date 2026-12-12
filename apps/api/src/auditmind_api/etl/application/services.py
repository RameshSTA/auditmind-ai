"""Application service for Spark SQL ETL pipelines.

Owns validation (definition shape, cron, known SQL keys), execution
(delegated to ``runner.execute_pipeline``), persistence of runs, lineage
edges, and the audit trail. The service never touches SQLAlchemy or HTTP —
those live behind the ``EtlRepository`` / ``EtlSource`` ports.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from auditmind_api.etl.application.runner import detect_engine, execute_pipeline, utcnow
from auditmind_api.etl.domain.cron import next_run as cron_next_run
from auditmind_api.etl.domain.cron import parse_cron
from auditmind_api.etl.domain.entities import (
    EtlEngine,
    LineageEdgeRecord,
    PipelineDefinition,
    PipelineRun,
    PipelineRunStatus,
    PipelineStage,
    example_pipeline_definition,
    is_valid_key,
    is_valid_table_name,
)
from auditmind_api.etl.domain.ports import (
    AuditTrailRecorder,
    EtlRepository,
    EtlSource,
    SparkSqlStore,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

_DQ_OPERATORS = {"==", "!=", ">", ">=", "<", "<="}
_STAGE_KINDS = {"bronze", "silver", "gold"}
_MAX_RUNS_LIST = 50


def validate_definition_shape(
    *,
    key: str,
    name: str,
    schedule_cron: str | None,
    stages: list[PipelineStage],
    known_sql_keys: list[str],
) -> None:
    """Pure validation shared by create and the example seeder."""
    if not is_valid_key(key):
        raise ValidationError(
            f"Pipeline key {key!r} must be lowercase letters, digits, '-' or '_', "
            "starting with a letter or digit."
        )
    if not name.strip():
        raise ValidationError("A pipeline needs a non-empty name.")
    if schedule_cron is not None:
        try:
            parse_cron(schedule_cron)
        except ValueError as exc:
            raise ValidationError(f"Invalid schedule_cron: {exc}") from exc
    if not stages:
        raise ValidationError("A pipeline needs at least one stage.")
    seen_targets: set[str] = set()
    for stage in stages:
        if stage.kind not in _STAGE_KINDS:
            raise ValidationError(
                f"Stage {stage.name!r} kind must be one of {sorted(_STAGE_KINDS)}."
            )
        if stage.sql_key not in known_sql_keys:
            raise ValidationError(
                f"Stage {stage.name!r} names unknown Spark SQL key {stage.sql_key!r}. "
                f"Known keys: {', '.join(known_sql_keys)}."
            )
        if not is_valid_table_name(stage.target_table):
            raise ValidationError(
                f"Stage {stage.name!r} target table {stage.target_table!r} is not a "
                "valid table name."
            )
        if stage.target_table in seen_targets:
            raise ValidationError(
                f"Target table {stage.target_table!r} is produced by more than one stage."
            )
        seen_targets.add(stage.target_table)
        for check in stage.dq_checks:
            if check.operator not in _DQ_OPERATORS:
                raise ValidationError(
                    f"DQ check {check.name!r} has unknown operator {check.operator!r}."
                )
            if not check.sql.strip().upper().startswith("SELECT"):
                raise ValidationError(f"DQ check {check.name!r} must be a SELECT statement.")


class EtlService:
    def __init__(
        self,
        repository: EtlRepository,
        sql_store: SparkSqlStore,
        source: EtlSource,
        audit_recorder: AuditTrailRecorder,
    ) -> None:
        self._repository = repository
        self._sql_store = sql_store
        self._source = source
        self._audit = audit_recorder

    async def list_definitions(self, engagement_id: str) -> list[PipelineDefinition]:
        return await self._repository.list_definitions(engagement_id)

    async def get_definition(self, definition_id: str, *, engagement_id: str) -> PipelineDefinition:
        definition = await self._repository.get_definition(definition_id)
        if definition is None or definition.engagement_id != engagement_id:
            raise NotFoundError(f"Pipeline {definition_id!r} not found.")
        return definition

    async def get_definition_sql(
        self, definition_id: str, *, engagement_id: str, stage_name: str
    ) -> tuple[PipelineStage, str]:
        definition = await self.get_definition(definition_id, engagement_id=engagement_id)
        for stage in definition.stages:
            if stage.name == stage_name:
                return stage, self._sql_store.load_sql(stage.sql_key)
        raise NotFoundError(f"Stage {stage_name!r} not found on pipeline {definition_id!r}.")

    async def create_definition(
        self,
        *,
        engagement_id: str,
        key: str,
        name: str,
        description: str,
        schedule_cron: str | None,
        stages: list[PipelineStage],
        source_dataset_keys: list[str],
        target_dataset_keys: list[str],
        actor_id: str,
    ) -> PipelineDefinition:
        validate_definition_shape(
            key=key,
            name=name,
            schedule_cron=schedule_cron,
            stages=stages,
            known_sql_keys=self._sql_store.sql_keys(),
        )
        existing = await self._repository.get_definition_by_key(
            engagement_id=engagement_id, key=key
        )
        if existing is not None:
            raise ValidationError(f"A pipeline with key {key!r} already exists on this engagement.")
        created = await self._repository.create_definition(
            PipelineDefinition(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                key=key,
                name=name.strip(),
                description=description,
                schedule_cron=schedule_cron,
                stages=stages,
                source_dataset_keys=source_dataset_keys,
                target_dataset_keys=target_dataset_keys,
                created_by=actor_id,
                created_at=utcnow(),
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="etl.pipeline_created",
            subject_type="etl_pipeline",
            subject_id=created.id,
            before_state=None,
            after_state={"key": key, "name": created.name, "stages": len(stages)},
        )
        return created

    async def ensure_example_pipeline(
        self, *, engagement_id: str, actor_id: str
    ) -> PipelineDefinition:
        """Idempotent: returns the existing example pipeline when present."""
        existing = await self._repository.get_definition_by_key(
            engagement_id=engagement_id, key="auditmind-medallion"
        )
        if existing is not None:
            return existing
        definition = example_pipeline_definition(engagement_id=engagement_id, created_by=actor_id)
        validate_definition_shape(
            key=definition.key,
            name=definition.name,
            schedule_cron=definition.schedule_cron,
            stages=definition.stages,
            known_sql_keys=self._sql_store.sql_keys(),
        )
        created = await self._repository.create_definition(
            PipelineDefinition(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                key=definition.key,
                name=definition.name,
                description=definition.description,
                schedule_cron=definition.schedule_cron,
                stages=definition.stages,
                source_dataset_keys=definition.source_dataset_keys,
                target_dataset_keys=definition.target_dataset_keys,
                created_by=actor_id,
                created_at=utcnow(),
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="etl.pipeline_created",
            subject_type="etl_pipeline",
            subject_id=created.id,
            before_state=None,
            after_state={"key": created.key, "example": True},
        )
        return created

    async def set_definition_active(
        self, definition_id: str, *, engagement_id: str, active: bool, actor_id: str
    ) -> PipelineDefinition:
        definition = await self.get_definition(definition_id, engagement_id=engagement_id)
        await self._repository.set_definition_active(definition_id, active=active)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="etl.pipeline_deactivated" if not active else "etl.pipeline_activated",
            subject_type="etl_pipeline",
            subject_id=definition_id,
            before_state={"is_active": definition.is_active},
            after_state={"is_active": active},
        )
        updated = await self._repository.get_definition(definition_id)
        assert updated is not None  # created above; repository round-trip
        return updated

    def next_run_at(self, definition: PipelineDefinition, from_dt: datetime) -> datetime | None:
        if not definition.schedule_cron:
            return None
        return cron_next_run(definition.schedule_cron, from_dt)

    def available_engine(self) -> EtlEngine:
        return detect_engine()

    async def run_pipeline(
        self,
        definition_id: str,
        *,
        engagement_id: str,
        actor_id: str,
    ) -> PipelineRun:
        definition, run, started_at = await self._begin_run(
            definition_id,
            engagement_id=engagement_id,
            actor_id=actor_id,
            status=PipelineRunStatus.RUNNING,
        )
        return await self._execute_run(
            definition, run, started_at, engagement_id=engagement_id, actor_id=actor_id
        )

    async def queue_pipeline_run(
        self, definition_id: str, *, engagement_id: str, actor_id: str
    ) -> PipelineRun:
        """Records a ``pending`` run and returns at once; a worker later calls
        :meth:`execute_queued_run`. Same validation as :meth:`run_pipeline`."""
        _, run, _ = await self._begin_run(
            definition_id,
            engagement_id=engagement_id,
            actor_id=actor_id,
            status=PipelineRunStatus.PENDING,
        )
        return run

    async def execute_queued_run(
        self, run_id: str, *, engagement_id: str, actor_id: str
    ) -> PipelineRun:
        """Worker side of :meth:`queue_pipeline_run`. Safe to call twice (the queue is
        at-least-once): a run that already finished is returned untouched."""
        run = await self.get_run(run_id, engagement_id=engagement_id)
        if run.status in (PipelineRunStatus.SUCCEEDED, PipelineRunStatus.FAILED):
            return run
        definition = await self.get_definition(run.pipeline_id, engagement_id=engagement_id)
        started_at = utcnow()
        running = await self._repository.update_run(
            PipelineRun(
                id=run.id,
                pipeline_id=run.pipeline_id,
                engagement_id=run.engagement_id,
                status=PipelineRunStatus.RUNNING,
                engine=run.engine,
                triggered_by=run.triggered_by,
                started_at=started_at,
            )
        )
        return await self._execute_run(
            definition, running, started_at, engagement_id=engagement_id, actor_id=actor_id
        )

    async def _begin_run(
        self,
        definition_id: str,
        *,
        engagement_id: str,
        actor_id: str,
        status: PipelineRunStatus,
    ) -> tuple[PipelineDefinition, PipelineRun, datetime]:
        definition = await self.get_definition(definition_id, engagement_id=engagement_id)
        if not definition.is_active:
            raise ValidationError("This pipeline is deactivated — activate it before running.")
        started_at = utcnow()
        run = await self._repository.create_run(
            PipelineRun(
                id=str(uuid.uuid4()),
                pipeline_id=definition.id,
                engagement_id=engagement_id,
                status=status,
                engine=detect_engine(),
                triggered_by=actor_id,
                started_at=started_at,
            )
        )
        return definition, run, started_at

    async def _execute_run(
        self,
        definition: PipelineDefinition,
        run: PipelineRun,
        started_at: datetime,
        *,
        engagement_id: str,
        actor_id: str,
    ) -> PipelineRun:
        snapshot = await self._source.snapshot(engagement_id=engagement_id)
        outcome = execute_pipeline(definition, snapshot=snapshot, sql_store=self._sql_store)
        finished_at = utcnow()
        completed = PipelineRun(
            id=run.id,
            pipeline_id=run.pipeline_id,
            engagement_id=run.engagement_id,
            status=(PipelineRunStatus.SUCCEEDED if outcome.succeeded else PipelineRunStatus.FAILED),
            engine=outcome.engine,
            stage_results=outcome.stage_results,
            dq_results=outcome.dq_results,
            error=outcome.error,
            triggered_by=actor_id,
            started_at=started_at,
            finished_at=finished_at,
        )
        await self._repository.update_run(completed)
        if outcome.succeeded:
            await self._repository.record_lineage_edges(
                [
                    LineageEdgeRecord(
                        id=str(uuid.uuid4()),
                        engagement_id=engagement_id,
                        pipeline_id=definition.id,
                        run_id=run.id,
                        source_dataset_key=source_key,
                        target_dataset_key=stage.target_table,
                        label=f"{stage.stage_name} (etl)",
                        count=stage.row_count or 0,
                        created_at=finished_at,
                    )
                    for stage in outcome.stage_results
                    for source_key in definition.source_dataset_keys
                    if stage.status.value == "succeeded"
                ]
            )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="etl.pipeline_run_succeeded" if outcome.succeeded else "etl.pipeline_run_failed",
            subject_type="etl_pipeline_run",
            subject_id=run.id,
            before_state={"pipeline_id": definition.id, "status": "running"},
            after_state={
                "status": completed.status.value,
                "engine": outcome.engine.value,
                "error": outcome.error,
            },
        )
        return completed

    async def rerun(self, run_id: str, *, engagement_id: str, actor_id: str) -> PipelineRun:
        """Idempotent re-run: a new run row for the same definition, executed
        from the current bronze snapshot — never a mutation of the old run."""
        original = await self._repository.get_run(run_id)
        if original is None or original.engagement_id != engagement_id:
            raise NotFoundError(f"Pipeline run {run_id!r} not found.")
        return await self.run_pipeline(
            original.pipeline_id, engagement_id=engagement_id, actor_id=actor_id
        )

    async def list_runs(
        self, *, engagement_id: str, pipeline_id: str | None, limit: int = _MAX_RUNS_LIST
    ) -> list[PipelineRun]:
        if pipeline_id is not None:
            await self.get_definition(pipeline_id, engagement_id=engagement_id)
        return await self._repository.list_runs(
            engagement_id=engagement_id,
            pipeline_id=pipeline_id,
            limit=max(1, min(limit, _MAX_RUNS_LIST)),
        )

    async def get_run(self, run_id: str, *, engagement_id: str) -> PipelineRun:
        run = await self._repository.get_run(run_id)
        if run is None or run.engagement_id != engagement_id:
            raise NotFoundError(f"Pipeline run {run_id!r} not found.")
        return run

    async def list_lineage_edges(self, engagement_id: str) -> list[LineageEdgeRecord]:
        return await self._repository.list_lineage_edges(engagement_id)
