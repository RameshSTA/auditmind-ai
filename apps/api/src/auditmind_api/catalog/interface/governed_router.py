"""HTTP routes for the Wave 6 governed catalog — assets, immutable versions
with time travel, the unified model/prompt registry, gateway visibility,
scheduled jobs, and "Ask the engagement".

Every write is audit-logged to the append-only trail (who governed what),
and every route is gated on engagement membership plus the role group the
action needs. Asset-level permissions (an asset's own read/write roles)
are enforced by the service, on top of the route gate.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from auditmind_api.catalog.application.governed_service import GovernedCatalogService
from auditmind_api.catalog.domain.governance_entities import (
    AssetVersion,
    CatalogAsset,
    GatewaySpendSummary,
    JobRun,
    RegistryModelEntry,
    RegistryPromptEntry,
    ScheduledJob,
)
from auditmind_api.catalog.interface.dependencies import (
    get_audit_recorder,
    get_governed_catalog_service,
)
from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["catalog"])


def _asset_response(asset: CatalogAsset) -> dict[str, object]:
    return {
        "id": asset.id,
        "engagement_id": asset.engagement_id,
        "asset_type": asset.asset_type,
        "name": asset.name,
        "source_table": asset.source_table,
        "source_id": asset.source_id,
        "owner": asset.owner,
        "description": asset.description,
        "read_roles": asset.read_roles,
        "write_roles": asset.write_roles,
        "created_by": asset.created_by,
        "created_at": asset.created_at.isoformat() if asset.created_at else None,
        "updated_at": asset.updated_at.isoformat() if asset.updated_at else None,
        "latest_version_no": asset.latest_version_no,
    }


def _version_response(version: AssetVersion) -> dict[str, object]:
    return {
        "id": version.id,
        "asset_id": version.asset_id,
        "version_no": version.version_no,
        "snapshot": version.snapshot,
        "content_hash": version.content_hash,
        "prev_hash": version.prev_hash,
        "entry_hash": version.entry_hash,
        "supersedes_version_id": version.supersedes_version_id,
        "note": version.note,
        "created_by": version.created_by,
        "created_at": version.created_at.isoformat() if version.created_at else None,
    }


def _job_response(job: ScheduledJob) -> dict[str, object]:
    return {
        "id": job.id,
        "engagement_id": job.engagement_id,
        "name": job.name,
        "kind": job.kind,
        "schedule": job.schedule,
        "enabled": job.enabled,
        "created_by": job.created_by,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def _job_run_response(run: JobRun) -> dict[str, object]:
    return {
        "id": run.id,
        "engagement_id": run.engagement_id,
        "job_id": run.job_id,
        "kind": run.kind,
        "status": run.status,
        "attempt": run.attempt,
        "duration_ms": run.duration_ms,
        "error": run.error,
        "alert_sent": run.alert_sent,
        "created_by": run.created_by,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _registry_model_response(model: RegistryModelEntry) -> dict[str, object]:
    return {
        "id": model.id,
        "kind": model.kind,
        "alias": model.alias,
        "vendor_model_id": model.vendor_model_id,
        "provider": model.provider,
        "status": model.status,
        "alias_role": model.alias_role,
        "traffic_share": model.traffic_share,
        "eval_scores": model.eval_scores,
        "approver": model.approver,
        "deployed_at": model.deployed_at.isoformat() if model.deployed_at else None,
        "rollback_target_id": model.rollback_target_id,
        "residency": model.residency,
        "eval_run_count": model.eval_run_count,
        "promotion_gate": model.promotion_gate,
    }


def _registry_prompt_response(prompt: RegistryPromptEntry) -> dict[str, object]:
    return {
        "id": prompt.id,
        "role": prompt.role,
        "version": prompt.version,
        "model_alias": prompt.model_alias,
        "status": prompt.status,
        "created_by": prompt.created_by,
        "created_at": prompt.created_at.isoformat() if prompt.created_at else None,
        "promoted_at": prompt.promoted_at.isoformat() if prompt.promoted_at else None,
    }


def _spend_response(summary: GatewaySpendSummary) -> dict[str, object]:
    return {
        "engagement_id": summary.engagement_id,
        "window_hours": summary.window_hours,
        "total_cost_usd": summary.total_cost_usd,
        "priced_call_count": summary.priced_call_count,
        "unpriced_call_count": summary.unpriced_call_count,
        "fallback_call_count": summary.fallback_call_count,
        "daily_budget_usd": summary.daily_budget_usd,
        "by_model": summary.by_model,
    }


def _parse_at(value: str | None) -> datetime:
    if value is None:
        raise ValidationError("Query parameter 'at' is required (ISO 8601 timestamp).")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError("Query parameter 'at' must be an ISO 8601 timestamp.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _iso(value: object) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _string_list(value: object, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValidationError(f"{field} must be a list of strings.")
    return list(value)


async def _audit(
    recorder: PostgresAuditTrailRecorder,
    *,
    engagement_id: str,
    actor_id: str,
    action: str,
    subject_type: str,
    subject_id: str,
    after_state: dict[str, object],
) -> None:
    await recorder.record(
        engagement_id=engagement_id,
        actor_id=actor_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        before_state=None,
        after_state=after_state,
    )


# --------------------------------------------------------------- assets


@router.get("/v1/engagements/{engagement_id}/catalog/governed/assets")
async def list_governed_assets(
    asset_type: str | None = None,
    owner: str | None = None,
    search: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    """Browse/search every governed asset, filtered by type, owner or text.
    Assets the caller's role may not read are omitted, not leaked as stubs."""
    assets = await service.list_assets(
        engagement_id=membership.engagement_id,
        role=membership.role.value,
        asset_type=asset_type,
        owner=owner,
        search=search,
    )
    return [_asset_response(a) for a in assets]


@router.post("/v1/engagements/{engagement_id}/catalog/governed/assets", status_code=201)
async def register_governed_asset(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Register one governed asset. Version 1 is written at the same time,
    so the asset is versioned from birth."""
    asset_type = body.get("asset_type")
    name = body.get("name")
    if not isinstance(asset_type, str) or not isinstance(name, str):
        raise ValidationError("asset_type and name are required strings.")
    source_table = body.get("source_table")
    source_id = body.get("source_id")
    owner = body.get("owner")
    description = body.get("description")
    asset = await service.register_asset(
        engagement_id=membership.engagement_id,
        asset_type=asset_type,
        name=name,
        source_table=source_table if isinstance(source_table, str) else None,
        source_id=source_id if isinstance(source_id, str) else None,
        owner=owner if isinstance(owner, str) else None,
        description=description if isinstance(description, str) else None,
        read_roles=_string_list(body.get("read_roles"), "read_roles"),
        write_roles=_string_list(body.get("write_roles"), "write_roles"),
        created_by=str(user.id),
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.asset_registered",
        subject_type="catalog_asset",
        subject_id=asset.id,
        after_state={"asset_type": asset.asset_type, "name": asset.name},
    )
    return _asset_response(asset)


@router.get("/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}")
async def get_governed_asset(
    asset_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> dict[str, object]:
    asset = await service.get_asset(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
    )
    return _asset_response(asset)


@router.patch("/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}")
async def update_governed_asset(
    asset_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Curate one asset (owner / description / permissions). The change is
    a new immutable version — curation never rewrites history."""
    owner = body.get("owner")
    description = body.get("description")
    asset = await service.update_asset(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
        owner=owner if isinstance(owner, str) else None,
        description=description if isinstance(description, str) else None,
        read_roles=(
            _string_list(body.get("read_roles"), "read_roles") if "read_roles" in body else None
        ),
        write_roles=(
            _string_list(body.get("write_roles"), "write_roles") if "write_roles" in body else None
        ),
        updated_by=str(user.id),
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.asset_updated",
        subject_type="catalog_asset",
        subject_id=asset.id,
        after_state={"version_no": asset.latest_version_no, "owner": asset.owner},
    )
    return _asset_response(asset)


@router.post(
    "/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}/lineage",
    status_code=201,
)
async def add_asset_lineage(
    asset_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Link a parent asset to a child asset (``asset_id`` is the child)."""
    parent_asset_id = body.get("parent_asset_id")
    relation = body.get("relation")
    if not isinstance(parent_asset_id, str) or not isinstance(relation, str):
        raise ValidationError("parent_asset_id and relation are required strings.")
    link = await service.add_lineage(
        engagement_id=membership.engagement_id,
        role=membership.role.value,
        parent_asset_id=parent_asset_id,
        child_asset_id=asset_id,
        relation=relation,
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.asset_lineage_added",
        subject_type="catalog_asset",
        subject_id=asset_id,
        after_state={
            "parent_asset_id": parent_asset_id,
            "relation": relation,
        },
    )
    return link


@router.get("/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}/lineage")
async def get_asset_lineage(
    asset_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> dict[str, object]:
    """The per-asset lineage view: ancestors, descendants, and the edges."""
    view = await service.asset_lineage(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
    )
    return {
        "asset": _asset_response(view.asset),
        "ancestors": [_asset_response(a) for a in view.ancestors],
        "descendants": [_asset_response(a) for a in view.descendants],
        "edges": [
            {
                "id": e.id,
                "parent_asset_id": e.parent_asset_id,
                "child_asset_id": e.child_asset_id,
                "relation": e.relation,
            }
            for e in view.edges
        ],
    }


# ------------------------------------------------------------- versions


@router.post(
    "/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}/versions",
    status_code=201,
)
async def add_asset_version(
    asset_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Record a correction as a new immutable version, linked to the version
    it supersedes. History is never mutated."""
    snapshot = body.get("snapshot")
    if not isinstance(snapshot, dict):
        raise ValidationError("snapshot is required and must be an object.")
    note = body.get("note")
    version = await service.add_version(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
        snapshot={str(k): v for k, v in snapshot.items()},
        note=note if isinstance(note, str) else None,
        created_by=str(user.id),
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.asset_version_added",
        subject_type="catalog_asset",
        subject_id=asset_id,
        after_state={"version_no": version.version_no, "entry_hash": version.entry_hash},
    )
    return _version_response(version)


@router.get("/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}/versions")
async def list_asset_versions(
    asset_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    versions = await service.list_versions(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
    )
    return [_version_response(v) for v in versions]


@router.get("/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}/versions/verify")
async def verify_asset_versions(
    asset_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> dict[str, object]:
    """Recomputes one asset's hash chain. ``chain_intact`` comes from
    recomputation, never from a stored flag."""
    return await service.verify_versions(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
    )


@router.get("/v1/engagements/{engagement_id}/catalog/governed/assets/{asset_id}/as-of")
async def asset_as_of(
    asset_id: str,
    at: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> dict[str, object]:
    """Time travel for one asset: the version effective at ``at``."""
    version = await service.version_as_of(
        engagement_id=membership.engagement_id,
        asset_id=asset_id,
        role=membership.role.value,
        at=_parse_at(at),
    )
    if version is None:
        return {"asset_id": asset_id, "version": None, "as_of": at}
    return {"asset_id": asset_id, "version": _version_response(version), "as_of": at}


@router.get("/v1/engagements/{engagement_id}/catalog/governed/time-travel")
async def time_travel(
    at: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> dict[str, object]:
    """Time travel for the engagement: "what did we know on 30 June?" —
    every asset with the version effective at ``at``, reconstructed from
    versions + the hash chain."""
    snapshot = await service.time_travel(
        engagement_id=membership.engagement_id,
        role=membership.role.value,
        at=_parse_at(at),
    )
    return {
        "engagement_id": snapshot.engagement_id,
        "as_of": snapshot.as_of.isoformat(),
        "assets": [
            {**a, "version_created_at": _iso(a["version_created_at"])} for a in snapshot.assets
        ],
        "counts_by_type": snapshot.counts_by_type,
        "chain_intact": snapshot.chain_intact,
    }


# ----------------------------------------------------- unified registry


@router.get("/v1/engagements/{engagement_id}/catalog/governed/registry/models")
async def list_registry_models(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    """The unified model registry: Wave 1 LLM versions + the fraud ensemble,
    each with its promotion gate and eval history."""
    models = await service.list_registry_models(engagement_id=membership.engagement_id)
    return [_registry_model_response(m) for m in models]


@router.get("/v1/engagements/{engagement_id}/catalog/governed/registry/prompts")
async def list_registry_prompts(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    """The unified prompt registry: every prompt version, with its model alias."""
    prompts = await service.list_registry_prompts()
    return [_registry_prompt_response(p) for p in prompts]


@router.post("/v1/engagements/{engagement_id}/catalog/governed/registry/sync")
async def sync_registry(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Imports the owning registries (LLM, ensemble, prompts) into the
    catalog as governed assets. Idempotent — re-running it registers only
    versions added since the last sync."""
    result = await service.sync_registry(
        engagement_id=membership.engagement_id, created_by=str(user.id)
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.registry_synced",
        subject_type="catalog",
        subject_id=membership.engagement_id,
        after_state=result,
    )
    return result


# -------------------------------------------------------------- gateway


@router.get("/v1/engagements/{engagement_id}/catalog/governed/gateway/events")
async def list_gateway_events(
    model_alias: str | None = None,
    user_id: str | None = None,
    limit: int = 50,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    """Gateway calls for the engagement: which model served which request,
    at what cost, and whether a fallback served it."""
    events = await service.gateway_events(
        engagement_id=membership.engagement_id,
        model_alias=model_alias,
        user_id=user_id,
        limit=limit,
    )
    return [{**e, "created_at": _iso(e["created_at"])} for e in events]


@router.get("/v1/engagements/{engagement_id}/catalog/governed/gateway/spend")
async def gateway_spend(
    window_hours: int = 24,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> dict[str, object]:
    """Trailing-window gateway spend per model, with the priced/unpriced
    split. A null cost means the model is unpriced — unknown, never free."""
    return _spend_response(
        await service.gateway_spend(
            engagement_id=membership.engagement_id, window_hours=window_hours
        )
    )


# ----------------------------------------------------------------- jobs


@router.get("/v1/engagements/{engagement_id}/catalog/governed/jobs")
async def list_scheduled_jobs(
    kind: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    jobs = await service.list_jobs(engagement_id=membership.engagement_id, kind=kind)
    return [_job_response(j) for j in jobs]


@router.post("/v1/engagements/{engagement_id}/catalog/governed/jobs", status_code=201)
async def create_scheduled_job(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Defines a scheduled job (ingestion / Xero sync / monitoring / eval).
    The catalog records the schedule; the Wave 2 machinery runs it."""
    name = body.get("name")
    kind = body.get("kind")
    schedule = body.get("schedule")
    if not all(isinstance(v, str) for v in (name, kind, schedule)):
        raise ValidationError("name, kind and schedule are required strings.")
    job = await service.create_job(
        engagement_id=membership.engagement_id,
        name=name,  # type: ignore[arg-type]
        kind=kind,  # type: ignore[arg-type]
        schedule=schedule,  # type: ignore[arg-type]
        created_by=str(user.id),
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.scheduled_job_created",
        subject_type="scheduled_job",
        subject_id=job.id,
        after_state={"name": job.name, "kind": job.kind, "schedule": job.schedule},
    )
    return _job_response(job)


@router.patch("/v1/engagements/{engagement_id}/catalog/governed/jobs/{job_id}")
async def set_job_enabled(
    job_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ValidationError("enabled must be a boolean.")
    job = await service.set_job_enabled(
        engagement_id=membership.engagement_id, job_id=job_id, enabled=enabled
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.scheduled_job_updated",
        subject_type="scheduled_job",
        subject_id=job.id,
        after_state={"enabled": job.enabled},
    )
    return _job_response(job)


@router.post("/v1/engagements/{engagement_id}/catalog/governed/job-runs", status_code=201)
async def record_job_run(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Records one job execution. Retries are separate rows with a higher
    attempt number; a failed run the team was told about carries
    ``alert_sent``."""
    kind = body.get("kind")
    status = body.get("status")
    if not isinstance(kind, str) or not isinstance(status, str):
        raise ValidationError("kind and status are required strings.")
    attempt = body.get("attempt", 1)
    if not isinstance(attempt, int) or isinstance(attempt, bool):
        raise ValidationError("attempt must be an integer.")
    duration_ms = body.get("duration_ms")
    if duration_ms is not None and not isinstance(duration_ms, int):
        raise ValidationError("duration_ms must be an integer.")
    job_id = body.get("job_id")
    error = body.get("error")
    run = await service.record_job_run(
        engagement_id=membership.engagement_id,
        job_id=job_id if isinstance(job_id, str) else None,
        kind=kind,
        status=status,
        attempt=attempt,
        duration_ms=duration_ms,
        error=error if isinstance(error, str) else None,
        alert_sent=body.get("alert_sent") is True,
        created_by=str(user.id),
    )
    await _audit(
        audit_recorder,
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.job_run_recorded",
        subject_type="job_run",
        subject_id=run.id,
        after_state={"kind": run.kind, "status": run.status, "attempt": run.attempt},
    )
    return _job_run_response(run)


@router.get("/v1/engagements/{engagement_id}/catalog/governed/jobs/runs")
async def list_job_run_history(
    kind: str | None = None,
    limit: int = 50,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    """One run history across the job machinery: catalog job runs plus the
    Wave 2 Xero sync and monitoring runs, newest first."""
    history = await service.job_run_history(
        engagement_id=membership.engagement_id, kind=kind, limit=limit
    )
    return [{**row, "started_at": _iso(row.get("started_at"))} for row in history]


# -------------------------------------------------- ask the engagement


@router.get("/v1/engagements/{engagement_id}/catalog/governed/ask/templates")
async def list_ask_templates(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
) -> list[dict[str, object]]:
    """The governed questions "Ask the engagement" can answer, with the
    keywords that route to each."""
    return service.list_ask_templates()


@router.post("/v1/engagements/{engagement_id}/catalog/governed/ask")
async def ask_engagement(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: GovernedCatalogService = Depends(get_governed_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Ask the engagement in plain language. The numbers in the answer are
    computed by deterministic SQL and shown with that SQL and its citations;
    the model only verbalises them, through the ``audit-primary`` alias,
    and with no live LLM the verbalisation is a fixed template sentence."""
    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValidationError("question is required.")
    answer = await service.ask(
        engagement_id=membership.engagement_id,
        question=question.strip(),
        run_by=str(user.id),
    )
    if answer.routed:
        await _audit(
            audit_recorder,
            engagement_id=membership.engagement_id,
            actor_id=str(user.id),
            action="catalog.ask_answered",
            subject_type="catalog_asset",
            subject_id=answer.asset_id or "",
            after_state={
                "question": question.strip(),
                "template_key": answer.template_key,
                "row_count": answer.row_count,
            },
        )
    return {
        "question": answer.question,
        "routed": answer.routed,
        "template_key": answer.template_key,
        "template_name": answer.template_name,
        "sql": answer.sql,
        "columns": answer.columns,
        "rows": answer.rows,
        "row_count": answer.row_count,
        "verbalisation": answer.verbalisation,
        "verbaliser_alias": answer.verbaliser_alias,
        "model_verbalised": answer.model_verbalised,
        "citations": answer.citations,
        "asset_id": answer.asset_id,
    }
