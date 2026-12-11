"""Postgres repository + source for the ETL context.

``PostgresEtlSource`` projects the engagement's real rows into the bronze
snapshot the compat engine seeds from — ids, statuses, vendors, amounts and
severities only. Full document text and raw payloads are never copied into
the engine: the medallion SQL needs the projections, not the payloads.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.etl.domain.entities import (
    DqCheck,
    DqCheckResult,
    EtlEngine,
    LineageEdgeRecord,
    PipelineDefinition,
    PipelineRun,
    PipelineRunStatus,
    PipelineStage,
    StageResult,
    StageStatus,
)
from auditmind_api.etl.domain.ports import SourceSnapshot
from auditmind_api.etl.infrastructure.models import (
    LineageEdgeModel,
    PipelineDefinitionModel,
    PipelineRunModel,
)


def _stage_from_dict(raw: dict[str, Any]) -> PipelineStage:
    return PipelineStage(
        name=str(raw["name"]),
        kind=str(raw["kind"]),
        sql_key=str(raw["sql_key"]),
        target_table=str(raw["target_table"]),
        dq_checks=[
            DqCheck(
                name=str(c["name"]),
                sql=str(c["sql"]),
                operator=str(c["operator"]),
                threshold=float(c["threshold"]),
            )
            for c in raw.get("dq_checks", [])
        ],
    )


def _stage_to_dict(stage: PipelineStage) -> dict[str, object]:
    return {
        "name": stage.name,
        "kind": stage.kind,
        "sql_key": stage.sql_key,
        "target_table": stage.target_table,
        "dq_checks": [
            {
                "name": c.name,
                "sql": c.sql,
                "operator": c.operator,
                "threshold": c.threshold,
            }
            for c in stage.dq_checks
        ],
    }


def _definition_to_entity(model: PipelineDefinitionModel) -> PipelineDefinition:
    return PipelineDefinition(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        key=model.key,
        name=model.name,
        description=model.description,
        schedule_cron=model.schedule_cron,
        stages=[_stage_from_dict(s) for s in model.stages or []],
        source_dataset_keys=list(model.source_dataset_keys or []),
        target_dataset_keys=list(model.target_dataset_keys or []),
        is_active=model.is_active,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _stage_result_from_dict(raw: dict[str, Any]) -> StageResult:
    return StageResult(
        stage_name=str(raw["stage_name"]),
        target_table=str(raw["target_table"]),
        status=StageStatus(str(raw["status"])),
        row_count=int(raw["row_count"]) if raw.get("row_count") is not None else None,
        duration_ms=int(raw["duration_ms"]),
        error=raw.get("error"),
        sample_rows=cast(list[dict[str, object]], raw.get("sample_rows") or []),
    )


def _stage_result_to_dict(result: StageResult) -> dict[str, object]:
    return {
        "stage_name": result.stage_name,
        "target_table": result.target_table,
        "status": result.status.value,
        "row_count": result.row_count,
        "duration_ms": result.duration_ms,
        "error": result.error,
        "sample_rows": result.sample_rows,
    }


def _dq_result_from_dict(raw: dict[str, Any]) -> DqCheckResult:
    return DqCheckResult(
        check_name=str(raw["check_name"]),
        stage_name=str(raw["stage_name"]),
        passed=bool(raw["passed"]),
        actual=float(raw["actual"]) if raw.get("actual") is not None else None,
        threshold=float(raw["threshold"]),
        operator=str(raw["operator"]),
        error=raw.get("error"),
    )


def _dq_result_to_dict(result: DqCheckResult) -> dict[str, object]:
    return {
        "check_name": result.check_name,
        "stage_name": result.stage_name,
        "passed": result.passed,
        "actual": result.actual,
        "threshold": result.threshold,
        "operator": result.operator,
        "error": result.error,
    }


def _run_to_entity(model: PipelineRunModel) -> PipelineRun:
    return PipelineRun(
        id=str(model.id),
        pipeline_id=str(model.pipeline_id),
        engagement_id=str(model.engagement_id),
        status=PipelineRunStatus(model.status),
        engine=EtlEngine(model.engine),
        stage_results=[_stage_result_from_dict(s) for s in model.stage_results or []],
        dq_results=[_dq_result_from_dict(d) for d in model.dq_results or []],
        error=model.error,
        triggered_by=str(model.triggered_by) if model.triggered_by is not None else None,
        started_at=model.started_at,
        finished_at=model.finished_at,
    )


def _edge_to_entity(model: LineageEdgeModel) -> LineageEdgeRecord:
    return LineageEdgeRecord(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        pipeline_id=str(model.pipeline_id),
        run_id=str(model.run_id),
        source_dataset_key=model.source_dataset_key,
        target_dataset_key=model.target_dataset_key,
        label=model.label,
        count=model.count,
        created_at=model.created_at,
    )


class PostgresEtlRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_definitions(self, engagement_id: str) -> list[PipelineDefinition]:
        result = await self._session.execute(
            select(PipelineDefinitionModel)
            .where(PipelineDefinitionModel.engagement_id == uuid.UUID(engagement_id))
            .order_by(PipelineDefinitionModel.created_at.desc(), PipelineDefinitionModel.id.desc())
        )
        return [_definition_to_entity(m) for m in result.scalars().all()]

    async def get_definition(self, definition_id: str) -> PipelineDefinition | None:
        result = await self._session.execute(
            select(PipelineDefinitionModel).where(
                PipelineDefinitionModel.id == uuid.UUID(definition_id)
            )
        )
        model = result.scalars().one_or_none()
        return _definition_to_entity(model) if model is not None else None

    async def get_definition_by_key(
        self, *, engagement_id: str, key: str
    ) -> PipelineDefinition | None:
        result = await self._session.execute(
            select(PipelineDefinitionModel).where(
                PipelineDefinitionModel.engagement_id == uuid.UUID(engagement_id),
                PipelineDefinitionModel.key == key,
            )
        )
        model = result.scalars().one_or_none()
        return _definition_to_entity(model) if model is not None else None

    async def create_definition(self, definition: PipelineDefinition) -> PipelineDefinition:
        model = PipelineDefinitionModel(
            id=uuid.UUID(definition.id),
            engagement_id=uuid.UUID(definition.engagement_id),
            key=definition.key,
            name=definition.name,
            description=definition.description,
            schedule_cron=definition.schedule_cron,
            stages=[_stage_to_dict(s) for s in definition.stages],
            source_dataset_keys=definition.source_dataset_keys,
            target_dataset_keys=definition.target_dataset_keys,
            is_active=definition.is_active,
            created_by=uuid.UUID(definition.created_by) if definition.created_by else None,
        )
        self._session.add(model)
        await self._session.flush()
        return _definition_to_entity(model)

    async def set_definition_active(self, definition_id: str, *, active: bool) -> None:
        result = await self._session.execute(
            select(PipelineDefinitionModel).where(
                PipelineDefinitionModel.id == uuid.UUID(definition_id)
            )
        )
        model = result.scalars().one_or_none()
        if model is not None:
            model.is_active = active
            await self._session.flush()

    async def create_run(self, run: PipelineRun) -> PipelineRun:
        model = PipelineRunModel(
            id=uuid.UUID(run.id),
            pipeline_id=uuid.UUID(run.pipeline_id),
            engagement_id=uuid.UUID(run.engagement_id),
            status=run.status.value,
            engine=run.engine.value,
            stage_results=[_stage_result_to_dict(s) for s in run.stage_results],
            dq_results=[_dq_result_to_dict(d) for d in run.dq_results],
            error=run.error,
            triggered_by=uuid.UUID(run.triggered_by) if run.triggered_by else None,
            started_at=run.started_at,
            finished_at=run.finished_at,
        )
        self._session.add(model)
        await self._session.flush()
        return _run_to_entity(model)

    async def update_run(self, run: PipelineRun) -> PipelineRun:
        result = await self._session.execute(
            select(PipelineRunModel).where(PipelineRunModel.id == uuid.UUID(run.id))
        )
        model = result.scalars().one_or_none()
        if model is None:
            raise ValueError(f"Pipeline run {run.id!r} not found.")
        model.status = run.status.value
        model.engine = run.engine.value
        model.stage_results = [_stage_result_to_dict(s) for s in run.stage_results]
        model.dq_results = [_dq_result_to_dict(d) for d in run.dq_results]
        model.error = run.error
        model.finished_at = run.finished_at
        await self._session.flush()
        return _run_to_entity(model)

    async def get_run(self, run_id: str) -> PipelineRun | None:
        result = await self._session.execute(
            select(PipelineRunModel).where(PipelineRunModel.id == uuid.UUID(run_id))
        )
        model = result.scalars().one_or_none()
        return _run_to_entity(model) if model is not None else None

    async def list_runs(
        self, *, engagement_id: str, pipeline_id: str | None, limit: int
    ) -> list[PipelineRun]:
        stmt = select(PipelineRunModel).where(
            PipelineRunModel.engagement_id == uuid.UUID(engagement_id)
        )
        if pipeline_id is not None:
            stmt = stmt.where(PipelineRunModel.pipeline_id == uuid.UUID(pipeline_id))
        result = await self._session.execute(
            stmt.order_by(PipelineRunModel.started_at.desc(), PipelineRunModel.id.desc()).limit(
                limit
            )
        )
        return [_run_to_entity(m) for m in result.scalars().all()]

    async def record_lineage_edges(self, edges: list[LineageEdgeRecord]) -> None:
        for edge in edges:
            self._session.add(
                LineageEdgeModel(
                    id=uuid.UUID(edge.id),
                    engagement_id=uuid.UUID(edge.engagement_id),
                    pipeline_id=uuid.UUID(edge.pipeline_id),
                    run_id=uuid.UUID(edge.run_id),
                    source_dataset_key=edge.source_dataset_key,
                    target_dataset_key=edge.target_dataset_key,
                    label=edge.label,
                    count=edge.count,
                )
            )
        if edges:
            await self._session.flush()

    async def list_lineage_edges(self, engagement_id: str) -> list[LineageEdgeRecord]:
        result = await self._session.execute(
            select(LineageEdgeModel)
            .where(LineageEdgeModel.engagement_id == uuid.UUID(engagement_id))
            .order_by(LineageEdgeModel.created_at.desc(), LineageEdgeModel.id.desc())
            .limit(200)
        )
        return [_edge_to_entity(m) for m in result.scalars().all()]


class PostgresEtlSource:
    """Projects the engagement's real source rows for the compat engine."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def snapshot(self, *, engagement_id: str) -> SourceSnapshot:
        documents = await self._session.execute(
            text(
                "SELECT id::text AS id, COALESCE(original_filename, '') AS title, "
                "status FROM ingestion.documents WHERE engagement_id = :eid"
            ),
            {"eid": engagement_id},
        )
        chunks = await self._session.execute(
            text(
                "SELECT id::text AS id, document_id::text AS document_id, "
                "COALESCE(char_length(text), 0) AS text_length "
                "FROM ingestion.chunks WHERE engagement_id = :eid"
            ),
            {"eid": engagement_id},
        )
        transactions = await self._session.execute(
            text(
                "SELECT id::text AS id, "
                "COALESCE(NULLIF(lower(trim(raw_payload->>'vendor_name')), ''), "
                "'unknown') AS vendor, "
                "COALESCE(amount, 0) AS amount, "
                "to_char(transaction_date, 'YYYY-MM-DD') AS txn_date "
                "FROM risk.transactions WHERE engagement_id = :eid"
            ),
            {"eid": engagement_id},
        )
        findings = await self._session.execute(
            text(
                "SELECT id::text AS id, COALESCE(title, '') AS title, severity, status "
                "FROM reporting.findings WHERE engagement_id = :eid"
            ),
            {"eid": engagement_id},
        )
        return SourceSnapshot(
            documents=[dict(row._mapping) for row in documents.fetchall()],
            chunks=[dict(row._mapping) for row in chunks.fetchall()],
            transactions=[
                {**dict(row._mapping), "amount": float(row._mapping["amount"])}
                for row in transactions.fetchall()
            ],
            findings=[dict(row._mapping) for row in findings.fetchall()],
        )
