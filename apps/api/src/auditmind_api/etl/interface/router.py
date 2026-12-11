"""HTTP routes for the ETL bounded context — Spark SQL pipeline definitions,
runs, lineage edges, and the stored SQL text itself.

Every mutation is written to the append-only audit trail. Reads require
engagement membership; creating, running, and re-running a pipeline require an
author role (auditor, fraud analyst, or compliance manager).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from auditmind_api.etl.application.services import EtlService
from auditmind_api.etl.domain.entities import (
    DqCheck,
    PipelineDefinition,
    PipelineRun,
    PipelineStage,
)
from auditmind_api.etl.interface.dependencies import enqueue_etl_run, get_etl_service
from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["etl"])


def _stage_response(stage: PipelineStage) -> dict[str, object]:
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


def _definition_response(
    definition: PipelineDefinition, *, next_run_at: datetime | None
) -> dict[str, object]:
    return {
        "id": definition.id,
        "engagement_id": definition.engagement_id,
        "key": definition.key,
        "name": definition.name,
        "description": definition.description,
        "schedule_cron": definition.schedule_cron,
        "next_run_at": next_run_at.isoformat() if next_run_at else None,
        "stages": [_stage_response(s) for s in definition.stages],
        "source_dataset_keys": definition.source_dataset_keys,
        "target_dataset_keys": definition.target_dataset_keys,
        "is_active": definition.is_active,
        "created_by": definition.created_by,
        "created_at": definition.created_at.isoformat() if definition.created_at else None,
    }


def _run_response(run: PipelineRun) -> dict[str, object]:
    return {
        "id": run.id,
        "pipeline_id": run.pipeline_id,
        "engagement_id": run.engagement_id,
        "status": run.status.value,
        "engine": run.engine.value,
        "stage_results": [
            {
                "stage_name": s.stage_name,
                "target_table": s.target_table,
                "status": s.status.value,
                "row_count": s.row_count,
                "duration_ms": s.duration_ms,
                "error": s.error,
                "sample_rows": s.sample_rows,
            }
            for s in run.stage_results
        ],
        "dq_results": [
            {
                "check_name": d.check_name,
                "stage_name": d.stage_name,
                "passed": d.passed,
                "actual": d.actual,
                "threshold": d.threshold,
                "operator": d.operator,
                "error": d.error,
            }
            for d in run.dq_results
        ],
        "error": run.error,
        "triggered_by": run.triggered_by,
        "duration_ms": run.duration_ms,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _parse_stages(raw: object) -> list[PipelineStage]:
    if not isinstance(raw, list) or not raw:
        raise ValidationError("A pipeline needs a non-empty 'stages' list.")
    stages: list[PipelineStage] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValidationError("Each stage must be an object.")
        name = item.get("name")
        kind = item.get("kind")
        sql_key = item.get("sql_key")
        target_table = item.get("target_table")
        if not all(isinstance(v, str) and v for v in (name, kind, sql_key, target_table)):
            raise ValidationError(
                "Each stage needs non-empty string 'name', 'kind', 'sql_key' and 'target_table'."
            )
        checks: list[DqCheck] = []
        raw_checks = item.get("dq_checks", [])
        if not isinstance(raw_checks, list):
            raise ValidationError("'dq_checks' must be a list.")
        for check in raw_checks:
            if not isinstance(check, dict):
                raise ValidationError("Each DQ check must be an object.")
            c_name, c_sql, c_op = check.get("name"), check.get("sql"), check.get("operator")
            c_threshold = check.get("threshold")
            if (
                not isinstance(c_name, str)
                or not isinstance(c_sql, str)
                or not isinstance(c_op, str)
                or not isinstance(c_threshold, int | float)
            ):
                raise ValidationError(
                    "Each DQ check needs string 'name', 'sql', 'operator' and numeric 'threshold'."
                )
            checks.append(
                DqCheck(name=c_name, sql=c_sql, operator=c_op, threshold=float(c_threshold))
            )
        stages.append(
            PipelineStage(
                name=str(name),
                kind=str(kind),
                sql_key=str(sql_key),
                target_table=str(target_table),
                dq_checks=checks,
            )
        )
    return stages


def _require_string(body: dict[str, object], field: str, *, required: bool) -> str | None:
    value = body.get(field)
    if value is None:
        if required:
            raise ValidationError(f"'{field}' is required.")
        return None
    if not isinstance(value, str):
        raise ValidationError(f"'{field}' must be a string.")
    return value


def _require_string_list(body: dict[str, object], field: str) -> list[str]:
    value = body.get(field, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValidationError(f"'{field}' must be a list of strings.")
    return [str(v) for v in value]


@router.get("/v1/engagements/{engagement_id}/etl/pipelines")
async def list_pipelines(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> list[dict[str, object]]:
    now = datetime.now()
    definitions = await etl_service.list_definitions(membership.engagement_id)
    return [
        _definition_response(d, next_run_at=etl_service.next_run_at(d, now)) for d in definitions
    ]


@router.post("/v1/engagements/{engagement_id}/etl/pipelines", status_code=201)
async def create_pipeline(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    key = _require_string(body, "key", required=True)
    name = _require_string(body, "name", required=True)
    assert key is not None and name is not None
    definition = await etl_service.create_definition(
        engagement_id=membership.engagement_id,
        key=key,
        name=name,
        description=_require_string(body, "description", required=False) or "",
        schedule_cron=_require_string(body, "schedule_cron", required=False),
        stages=_parse_stages(body.get("stages")),
        source_dataset_keys=_require_string_list(body, "source_dataset_keys"),
        target_dataset_keys=_require_string_list(body, "target_dataset_keys"),
        actor_id=str(user.id),
    )
    return _definition_response(definition, next_run_at=None)


@router.post("/v1/engagements/{engagement_id}/etl/example", status_code=201)
async def ensure_example_pipeline(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    """Seeds (idempotently) the built-in AuditMind medallion pipeline."""
    definition = await etl_service.ensure_example_pipeline(
        engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return _definition_response(definition, next_run_at=None)


@router.get("/v1/engagements/{engagement_id}/etl/pipelines/{pipeline_id}")
async def get_pipeline(
    pipeline_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    definition = await etl_service.get_definition(
        pipeline_id, engagement_id=membership.engagement_id
    )
    return _definition_response(
        definition, next_run_at=etl_service.next_run_at(definition, datetime.now())
    )


@router.get("/v1/engagements/{engagement_id}/etl/pipelines/{pipeline_id}/sql/{stage_name}")
async def get_pipeline_stage_sql(
    pipeline_id: str,
    stage_name: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    stage, sql = await etl_service.get_definition_sql(
        pipeline_id, engagement_id=membership.engagement_id, stage_name=stage_name
    )
    return {
        "pipeline_id": pipeline_id,
        "stage_name": stage.name,
        "sql_key": stage.sql_key,
        "target_table": stage.target_table,
        "sql": sql,
    }


@router.post(
    "/v1/engagements/{engagement_id}/etl/pipelines/{pipeline_id}/activate",
    status_code=200,
)
async def set_pipeline_active(
    pipeline_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    active = body.get("is_active")
    if not isinstance(active, bool):
        raise ValidationError("'is_active' must be a boolean.")
    definition = await etl_service.set_definition_active(
        pipeline_id,
        engagement_id=membership.engagement_id,
        active=active,
        actor_id=str(user.id),
    )
    return _definition_response(definition, next_run_at=None)


@router.post("/v1/engagements/{engagement_id}/etl/pipelines/{pipeline_id}/run", status_code=201)
async def run_pipeline(
    pipeline_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    run = await etl_service.run_pipeline(
        pipeline_id, engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return _run_response(run)


@router.post(
    "/v1/engagements/{engagement_id}/etl/pipelines/{pipeline_id}/run-async", status_code=202
)
async def run_pipeline_async(
    pipeline_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    """Queues a run and returns at once (202) with the run in ``pending``; a worker executes it
    (``scripts/run_worker.py``). Poll ``GET .../etl/runs`` for the outcome. Unlike the
    synchronous ``/run``, this holds no request open for the length of the pipeline."""
    run = await etl_service.queue_pipeline_run(
        pipeline_id, engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    await enqueue_etl_run(
        run_id=run.id, engagement_id=membership.engagement_id, user_id=str(user.id)
    )
    return _run_response(run)


@router.get("/v1/engagements/{engagement_id}/etl/runs")
async def list_runs(
    limit: int = Query(default=20, ge=1, le=50),
    pipeline_id: str | None = Query(default=None),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> list[dict[str, object]]:
    runs = await etl_service.list_runs(
        engagement_id=membership.engagement_id, pipeline_id=pipeline_id, limit=limit
    )
    return [_run_response(r) for r in runs]


@router.get("/v1/engagements/{engagement_id}/etl/runs/{run_id}")
async def get_run(
    run_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    run = await etl_service.get_run(run_id, engagement_id=membership.engagement_id)
    return _run_response(run)


@router.post("/v1/engagements/{engagement_id}/etl/runs/{run_id}/rerun", status_code=201)
async def rerun_pipeline(
    run_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    run = await etl_service.rerun(
        run_id, engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return _run_response(run)


@router.get("/v1/engagements/{engagement_id}/etl/lineage")
async def list_lineage_edges(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> list[dict[str, object]]:
    edges = await etl_service.list_lineage_edges(membership.engagement_id)
    return [
        {
            "id": e.id,
            "pipeline_id": e.pipeline_id,
            "run_id": e.run_id,
            "source_dataset_key": e.source_dataset_key,
            "target_dataset_key": e.target_dataset_key,
            "label": e.label,
            "count": e.count,
            "created_at": e.created_at.isoformat() if e.created_at else None,
        }
        for e in edges
    ]


@router.get("/v1/engagements/{engagement_id}/etl/engine")
async def get_available_engine(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    etl_service: EtlService = Depends(get_etl_service),
) -> dict[str, object]:
    """Which engine this API process would use for a run — surfaced so the UI
    can label runs honestly instead of assuming Spark is present."""
    engine = etl_service.available_engine()
    return {
        "engine": engine.value,
        "spark_available": engine.value == "pyspark-local",
        "note": (
            "PySpark local mode."
            if engine.value == "pyspark-local"
            else "PySpark is not installed in this process; runs execute the same "
            "Spark SQL text against an in-memory SQLite database (sqlite-compat). "
            "No live Spark cluster is involved."
        ),
    }
