"""Wave 6 governed-catalog infrastructure — Postgres repositories for the
catalog's own tables, plus the ``CatalogSource`` extensions that read the
owning registries (agent LLM registry, risk ensemble registry, prompt
versions, gateway usage, Wave 2 job runs) through raw SQL.

Cross-context reads follow the established pattern: parameterised raw SQL
over the other context's tables, never that context's internals. The
ensemble's eval evidence comes from ``risk.experiments`` (the latest
experiment metrics recorded against a model version, if any); an ensemble
version with no experiment simply has no measured scores, and its gate
fails closed rather than inventing a pass.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from auditmind_api.catalog.domain.governance_entities import (
    AssetLineageLink,
    AssetVersion,
    CatalogAsset,
    GatewayEvent,
    GatewaySpendSummary,
    JobRun,
    RegistryModelEntry,
    RegistryPromptEntry,
    ScheduledJob,
)
from auditmind_api.catalog.domain.registry import evaluate_ensemble_gate
from auditmind_api.catalog.infrastructure.governed_models import (
    AssetLineageModel,
    AssetVersionModel,
    CatalogAssetModel,
    JobRunModel,
    ScheduledJobModel,
)
from auditmind_api.catalog.infrastructure.repository import (
    PostgresCatalogSource,
    _jsonable,
)


def _roles(value: object) -> list[str]:
    if isinstance(value, str):
        parsed = json.loads(value)
        return [str(v) for v in parsed] if isinstance(parsed, list) else []
    if isinstance(value, list):
        return [str(v) for v in value]
    return []


def _to_asset(model: CatalogAssetModel, latest_version_no: int | None = None) -> CatalogAsset:
    return CatalogAsset(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        asset_type=model.asset_type,
        name=model.name,
        source_table=model.source_table,
        source_id=str(model.source_id) if model.source_id else None,
        owner=model.owner,
        description=model.description,
        read_roles=_roles(model.read_roles),
        write_roles=_roles(model.write_roles),
        created_by=str(model.created_by) if model.created_by else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
        latest_version_no=latest_version_no,
    )


def _to_version(model: AssetVersionModel) -> AssetVersion:
    snapshot = model.snapshot
    if isinstance(snapshot, str):
        snapshot = json.loads(snapshot)
    return AssetVersion(
        id=str(model.id),
        asset_id=str(model.asset_id),
        engagement_id=str(model.engagement_id),
        version_no=model.version_no,
        snapshot=dict(snapshot or {}),
        content_hash=model.content_hash,
        prev_hash=model.prev_hash,
        entry_hash=model.entry_hash,
        supersedes_version_id=(
            str(model.supersedes_version_id) if model.supersedes_version_id else None
        ),
        note=model.note,
        created_by=str(model.created_by) if model.created_by else None,
        created_at=model.created_at,
    )


def _to_job(model: ScheduledJobModel) -> ScheduledJob:
    return ScheduledJob(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        name=model.name,
        kind=model.kind,
        schedule=model.schedule,
        enabled=model.enabled,
        created_by=str(model.created_by) if model.created_by else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _to_job_run(model: JobRunModel) -> JobRun:
    return JobRun(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        job_id=str(model.job_id) if model.job_id else None,
        kind=model.kind,
        status=model.status,
        attempt=model.attempt,
        duration_ms=model.duration_ms,
        error=model.error,
        alert_sent=model.alert_sent,
        created_by=str(model.created_by) if model.created_by else None,
        started_at=model.started_at,
        finished_at=model.finished_at,
    )


class PostgresAssetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, *, asset_id: str, engagement_id: str) -> CatalogAsset | None:
        result = await self._session.execute(
            select(CatalogAssetModel).where(
                CatalogAssetModel.id == asset_id,
                CatalogAssetModel.engagement_id == engagement_id,
            )
        )
        model = result.scalars().first()
        if model is None:
            return None
        return _to_asset(model, await self._latest_version_no(str(model.id)))

    async def get_by_source(
        self, *, engagement_id: str, source_table: str, source_id: str
    ) -> CatalogAsset | None:
        result = await self._session.execute(
            select(CatalogAssetModel).where(
                CatalogAssetModel.engagement_id == engagement_id,
                CatalogAssetModel.source_table == source_table,
                CatalogAssetModel.source_id == source_id,
            )
        )
        model = result.scalars().first()
        return _to_asset(model) if model else None

    async def list_for_engagement(
        self,
        *,
        engagement_id: str,
        asset_type: str | None,
        owner: str | None,
        search: str | None,
    ) -> list[CatalogAsset]:
        query = select(CatalogAssetModel).where(CatalogAssetModel.engagement_id == engagement_id)
        if asset_type is not None:
            query = query.where(CatalogAssetModel.asset_type == asset_type)
        if owner is not None:
            query = query.where(CatalogAssetModel.owner == owner)
        if search:
            like = f"%{search}%"
            query = query.where(
                CatalogAssetModel.name.ilike(like) | CatalogAssetModel.description.ilike(like)
            )
        query = query.order_by(CatalogAssetModel.asset_type, CatalogAssetModel.name)
        result = await self._session.execute(query)
        assets = [_to_asset(m) for m in result.scalars().all()]
        version_nos = await self._latest_version_nos([a.id for a in assets])
        return [
            CatalogAsset(
                id=a.id,
                engagement_id=a.engagement_id,
                asset_type=a.asset_type,
                name=a.name,
                source_table=a.source_table,
                source_id=a.source_id,
                owner=a.owner,
                description=a.description,
                read_roles=a.read_roles,
                write_roles=a.write_roles,
                created_by=a.created_by,
                created_at=a.created_at,
                updated_at=a.updated_at,
                latest_version_no=version_nos.get(a.id),
            )
            for a in assets
        ]

    async def create(self, asset: CatalogAsset) -> CatalogAsset:
        model = CatalogAssetModel(
            id=uuid.UUID(asset.id),
            engagement_id=uuid.UUID(asset.engagement_id),
            asset_type=asset.asset_type,
            name=asset.name,
            source_table=asset.source_table,
            source_id=uuid.UUID(asset.source_id) if asset.source_id else None,
            owner=asset.owner,
            description=asset.description,
            read_roles=list(asset.read_roles),
            write_roles=list(asset.write_roles),
            created_by=uuid.UUID(asset.created_by) if asset.created_by else None,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_asset(model, asset.latest_version_no)

    async def update(self, asset: CatalogAsset) -> CatalogAsset:
        result = await self._session.execute(
            select(CatalogAssetModel).where(CatalogAssetModel.id == asset.id)
        )
        model = result.scalar_one()
        model.owner = asset.owner
        model.description = asset.description
        model.read_roles = list(asset.read_roles)
        model.write_roles = list(asset.write_roles)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_asset(model, asset.latest_version_no)

    async def add_lineage(
        self,
        *,
        engagement_id: str,
        parent_asset_id: str,
        child_asset_id: str,
        relation: str,
    ) -> AssetLineageLink:
        model = AssetLineageModel(
            engagement_id=uuid.UUID(engagement_id),
            parent_asset_id=uuid.UUID(parent_asset_id),
            child_asset_id=uuid.UUID(child_asset_id),
            relation=relation,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return AssetLineageLink(
            id=str(model.id),
            engagement_id=engagement_id,
            parent_asset_id=parent_asset_id,
            child_asset_id=child_asset_id,
            relation=relation,
            created_at=model.created_at,
        )

    async def lineage_for_asset(
        self, *, engagement_id: str, asset_id: str
    ) -> tuple[list[CatalogAsset], list[CatalogAsset], list[AssetLineageLink]]:
        """Ancestors = everything upstream of this asset, descendants =
        everything downstream, found by walking the edge table both ways.
        The walk is bounded (depth 20, visited set) so a corrupt cycle
        cannot loop forever."""
        result = await self._session.execute(
            select(AssetLineageModel).where(AssetLineageModel.engagement_id == engagement_id)
        )
        edge_models = result.scalars().all()
        edges = [
            AssetLineageLink(
                id=str(m.id),
                engagement_id=engagement_id,
                parent_asset_id=str(m.parent_asset_id),
                child_asset_id=str(m.child_asset_id),
                relation=m.relation,
                created_at=m.created_at,
            )
            for m in edge_models
        ]
        parents: dict[str, list[str]] = {}
        children: dict[str, list[str]] = {}
        for edge in edges:
            parents.setdefault(edge.child_asset_id, []).append(edge.parent_asset_id)
            children.setdefault(edge.parent_asset_id, []).append(edge.child_asset_id)

        def _walk(start: str, graph: dict[str, list[str]]) -> list[str]:
            seen: list[str] = []
            frontier = [start]
            for _ in range(20):
                nxt: list[str] = []
                for node in frontier:
                    for neighbour in graph.get(node, []):
                        if neighbour not in seen and neighbour != start:
                            seen.append(neighbour)
                            nxt.append(neighbour)
                if not nxt:
                    break
                frontier = nxt
            return seen

        ancestor_ids = _walk(asset_id, parents)
        descendant_ids = _walk(asset_id, children)
        wanted = set(ancestor_ids) | set(descendant_ids)
        assets: dict[str, CatalogAsset] = {}
        if wanted:
            asset_rows = await self._session.execute(
                select(CatalogAssetModel).where(
                    CatalogAssetModel.engagement_id == engagement_id,
                    CatalogAssetModel.id.in_([uuid.UUID(a) for a in wanted]),
                )
            )
            assets = {str(m.id): _to_asset(m) for m in asset_rows.scalars().all()}
        relevant = [
            e
            for e in edges
            if e.parent_asset_id in wanted | {asset_id} and e.child_asset_id in wanted | {asset_id}
        ]
        return (
            [assets[i] for i in ancestor_ids if i in assets],
            [assets[i] for i in descendant_ids if i in assets],
            relevant,
        )

    async def _latest_version_no(self, asset_id: str) -> int | None:
        result = await self._session.execute(
            select(func.max(AssetVersionModel.version_no)).where(
                AssetVersionModel.asset_id == asset_id
            )
        )
        value = result.scalar_one()
        return int(value) if value is not None else None

    async def _latest_version_nos(self, asset_ids: list[str]) -> dict[str, int]:
        if not asset_ids:
            return {}
        result = await self._session.execute(
            select(
                AssetVersionModel.asset_id,
                func.max(AssetVersionModel.version_no),
            )
            .where(AssetVersionModel.asset_id.in_([uuid.UUID(a) for a in asset_ids]))
            .group_by(AssetVersionModel.asset_id)
        )
        return {str(asset_id): int(no) for asset_id, no in result.all()}


class PostgresAssetVersionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest_for_asset(self, *, asset_id: str) -> AssetVersion | None:
        result = await self._session.execute(
            select(AssetVersionModel)
            .where(AssetVersionModel.asset_id == asset_id)
            .order_by(AssetVersionModel.version_no.desc())
            .limit(1)
        )
        model = result.scalars().first()
        return _to_version(model) if model else None

    async def list_for_asset(self, *, asset_id: str, engagement_id: str) -> list[AssetVersion]:
        result = await self._session.execute(
            select(AssetVersionModel)
            .where(
                AssetVersionModel.asset_id == asset_id,
                AssetVersionModel.engagement_id == engagement_id,
            )
            .order_by(AssetVersionModel.version_no)
        )
        return [_to_version(m) for m in result.scalars().all()]

    async def as_of(self, *, asset_id: str, at: datetime) -> AssetVersion | None:
        result = await self._session.execute(
            select(AssetVersionModel)
            .where(
                AssetVersionModel.asset_id == asset_id,
                AssetVersionModel.created_at <= at,
            )
            .order_by(AssetVersionModel.version_no.desc())
            .limit(1)
        )
        model = result.scalars().first()
        return _to_version(model) if model else None

    async def list_as_of(self, *, engagement_id: str, at: datetime) -> list[AssetVersion]:
        """The version of every asset that was effective at ``at``: the
        latest version per asset whose ``created_at`` is not after ``at``.
        Assets with no version yet at that time are absent."""
        result = await self._session.execute(
            text(
                "SELECT DISTINCT ON (asset_id) id FROM catalog.asset_versions "
                "WHERE engagement_id = :eid AND created_at <= :at "
                "ORDER BY asset_id, version_no DESC"
            ),
            {"eid": engagement_id, "at": at},
        )
        ids = [row.id for row in result.all()]
        if not ids:
            return []
        rows = await self._session.execute(
            select(AssetVersionModel)
            .where(AssetVersionModel.id.in_(ids))
            .order_by(AssetVersionModel.asset_id)
        )
        return [_to_version(m) for m in rows.scalars().all()]

    async def create(self, version: AssetVersion) -> AssetVersion:
        model = AssetVersionModel(
            id=uuid.UUID(version.id),
            asset_id=uuid.UUID(version.asset_id),
            engagement_id=uuid.UUID(version.engagement_id),
            version_no=version.version_no,
            snapshot=dict(version.snapshot),
            content_hash=version.content_hash,
            prev_hash=version.prev_hash,
            entry_hash=version.entry_hash,
            supersedes_version_id=(
                uuid.UUID(version.supersedes_version_id) if version.supersedes_version_id else None
            ),
            note=version.note,
            created_by=uuid.UUID(version.created_by) if version.created_by else None,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_version(model)


class PostgresScheduledJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, *, job_id: str, engagement_id: str) -> ScheduledJob | None:
        result = await self._session.execute(
            select(ScheduledJobModel).where(
                ScheduledJobModel.id == job_id,
                ScheduledJobModel.engagement_id == engagement_id,
            )
        )
        model = result.scalars().first()
        return _to_job(model) if model else None

    async def list_for_engagement(
        self, *, engagement_id: str, kind: str | None
    ) -> list[ScheduledJob]:
        query = select(ScheduledJobModel).where(ScheduledJobModel.engagement_id == engagement_id)
        if kind is not None:
            query = query.where(ScheduledJobModel.kind == kind)
        result = await self._session.execute(query.order_by(ScheduledJobModel.name))
        return [_to_job(m) for m in result.scalars().all()]

    async def create(self, job: ScheduledJob) -> ScheduledJob:
        model = ScheduledJobModel(
            id=uuid.UUID(job.id),
            engagement_id=uuid.UUID(job.engagement_id),
            name=job.name,
            kind=job.kind,
            schedule=job.schedule,
            enabled=job.enabled,
            created_by=uuid.UUID(job.created_by) if job.created_by else None,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_job(model)

    async def update(self, job: ScheduledJob) -> ScheduledJob:
        result = await self._session.execute(
            select(ScheduledJobModel).where(ScheduledJobModel.id == job.id)
        )
        model = result.scalar_one()
        model.enabled = job.enabled
        await self._session.flush()
        await self._session.refresh(model)
        return _to_job(model)


class PostgresJobRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_engagement(
        self, *, engagement_id: str, kind: str | None, limit: int
    ) -> list[JobRun]:
        query = select(JobRunModel).where(JobRunModel.engagement_id == engagement_id)
        if kind is not None:
            query = query.where(JobRunModel.kind == kind)
        result = await self._session.execute(
            query.order_by(JobRunModel.started_at.desc()).limit(limit)
        )
        return [_to_job_run(m) for m in result.scalars().all()]

    async def create(self, run: JobRun) -> JobRun:
        model = JobRunModel(
            id=uuid.UUID(run.id),
            engagement_id=uuid.UUID(run.engagement_id),
            job_id=uuid.UUID(run.job_id) if run.job_id else None,
            kind=run.kind,
            status=run.status,
            attempt=run.attempt,
            duration_ms=run.duration_ms,
            error=run.error,
            alert_sent=run.alert_sent,
            created_by=uuid.UUID(run.created_by) if run.created_by else None,
            started_at=run.started_at or datetime.now(UTC),
            finished_at=run.finished_at,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_job_run(model)


class GovernedCatalogSource(PostgresCatalogSource):
    """Wave 6 read extensions for ``PostgresCatalogSource`` — the dataset
    methods are inherited, so the governed service gets one source that
    satisfies the whole ``CatalogSource`` port. The composition layer wires
    this behind the governed service; the Phase 2 service keeps the plain
    source, untouched."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_llm_models(self) -> list[RegistryModelEntry]:
        result = await self._session.execute(
            text(
                "SELECT id, alias, vendor_model_id, provider, status, alias_role, "
                "traffic_share, eval_scores, approver, deployed_at, "
                "rollback_target_id, residency FROM agent.llm_model_versions "
                "ORDER BY alias, created_at DESC"
            )
        )
        entries: list[RegistryModelEntry] = []
        for row in result.all():
            scores = row.eval_scores
            if isinstance(scores, str):
                scores = json.loads(scores)
            entries.append(
                RegistryModelEntry(
                    id=str(row.id),
                    kind="llm",
                    alias=str(row.alias),
                    vendor_model_id=row.vendor_model_id,
                    provider=row.provider,
                    status=str(row.status),
                    alias_role=str(row.alias_role),
                    traffic_share=int(row.traffic_share),
                    eval_scores=dict(scores or {}),
                    approver=str(row.approver) if row.approver else None,
                    deployed_at=row.deployed_at,
                    rollback_target_id=(
                        str(row.rollback_target_id) if row.rollback_target_id else None
                    ),
                    residency=row.residency,
                    promotion_gate={},
                )
            )
        return entries

    async def list_ensemble_models(self) -> list[RegistryModelEntry]:
        result = await self._session.execute(
            text(
                "SELECT mv.id, mv.version, mv.is_active, mv.is_archived, "
                "mv.created_by, mv.created_at, "
                "(SELECT e.metrics FROM risk.experiments e "
                " WHERE e.model_version_id = mv.id "
                " ORDER BY e.created_at DESC LIMIT 1) AS latest_metrics "
                "FROM risk.model_versions mv ORDER BY mv.created_at DESC"
            )
        )
        entries: list[RegistryModelEntry] = []
        for row in result.all():
            metrics = row.latest_metrics
            if isinstance(metrics, str):
                metrics = json.loads(metrics)
            scores: dict[str, object] = {str(k): float(v) for k, v in dict(metrics or {}).items()}
            status = "archived" if row.is_archived else ("prod" if row.is_active else "dev")
            entries.append(
                RegistryModelEntry(
                    id=str(row.id),
                    kind="ensemble",
                    alias=f"fraud-ensemble {row.version}",
                    vendor_model_id=None,
                    provider="auditmind-ensemble",
                    status=status,
                    alias_role="champion" if row.is_active else "challenger",
                    traffic_share=100 if row.is_active else 0,
                    eval_scores=scores,
                    approver=str(row.created_by) if row.created_by else None,
                    deployed_at=row.created_at,
                    rollback_target_id=None,
                    residency=None,
                    promotion_gate=evaluate_ensemble_gate(scores),
                )
            )
        return entries

    async def list_prompts(self) -> list[RegistryPromptEntry]:
        result = await self._session.execute(
            text(
                "SELECT id, role, version, model_alias, status, created_by, "
                "created_at, promoted_at FROM agent.prompt_versions "
                "ORDER BY role, version DESC"
            )
        )
        return [
            RegistryPromptEntry(
                id=str(row.id),
                role=str(row.role),
                version=int(row.version),
                model_alias=str(row.model_alias),
                status=str(row.status),
                created_by=str(row.created_by) if row.created_by else None,
                created_at=row.created_at,
                promoted_at=row.promoted_at,
            )
            for row in result.all()
        ]

    async def count_eval_runs_for_alias(self, *, engagement_id: str, model_alias: str) -> int:
        result = await self._session.execute(
            text(
                "SELECT COUNT(*) FROM agent.eval_runs "
                "WHERE engagement_id = :eid AND model_alias = :alias"
            ),
            {"eid": engagement_id, "alias": model_alias},
        )
        return int(result.scalar_one())

    async def latest_eval_scores_for_alias(
        self, *, engagement_id: str, model_alias: str
    ) -> dict[str, object] | None:
        result = await self._session.execute(
            text(
                "SELECT aggregate FROM agent.eval_runs "
                "WHERE engagement_id = :eid AND model_alias = :alias "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"eid": engagement_id, "alias": model_alias},
        )
        row = result.first()
        if row is None:
            return None
        aggregate = row.aggregate
        if isinstance(aggregate, str):
            aggregate = json.loads(aggregate)
        return dict(aggregate or {})

    async def gateway_events(
        self,
        *,
        engagement_id: str,
        model_alias: str | None,
        user_id: str | None,
        limit: int,
    ) -> list[GatewayEvent]:
        sql = (
            "SELECT id, engagement_id, user_id, model_alias, prompt_tokens, "
            "completion_tokens, latency_ms, cost_usd, fallback_used, "
            "fallback_model, created_at FROM agent.llm_usage "
            "WHERE engagement_id = :eid"
        )
        params: dict[str, object] = {"eid": engagement_id, "limit": limit}
        if model_alias is not None:
            sql += " AND model_alias = :alias"
            params["alias"] = model_alias
        if user_id is not None:
            sql += " AND user_id = :uid"
            params["uid"] = user_id
        sql += " ORDER BY created_at DESC LIMIT :limit"
        result = await self._session.execute(text(sql), params)
        return [
            GatewayEvent(
                id=str(row.id),
                engagement_id=str(row.engagement_id),
                user_id=str(row.user_id),
                model_alias=str(row.model_alias),
                prompt_tokens=int(row.prompt_tokens),
                completion_tokens=int(row.completion_tokens),
                latency_ms=float(row.latency_ms),
                cost_usd=float(row.cost_usd) if row.cost_usd is not None else None,
                fallback_used=bool(row.fallback_used),
                fallback_model=row.fallback_model,
                created_at=row.created_at,
            )
            for row in result.all()
        ]

    async def gateway_spend_summary(
        self, *, engagement_id: str, window_hours: int
    ) -> GatewaySpendSummary:
        since = datetime.now() - timedelta(hours=window_hours)
        result = await self._session.execute(
            text(
                "SELECT model_alias, COUNT(*) AS calls, "
                "SUM(cost_usd) AS spend, "
                "SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unpriced, "
                "SUM(CASE WHEN fallback_used THEN 1 ELSE 0 END) AS fallbacks "
                "FROM agent.llm_usage "
                "WHERE engagement_id = :eid AND created_at >= :since "
                "GROUP BY model_alias ORDER BY spend DESC NULLS LAST"
            ),
            {"eid": engagement_id, "since": since},
        )
        by_model: list[dict[str, object]] = []
        total: float | None = None
        priced = 0
        unpriced = 0
        fallbacks = 0
        for row in result.all():
            calls = int(row.calls)
            spend = float(row.spend) if row.spend is not None else None
            if spend is not None:
                total = (total or 0.0) + spend
                priced += calls - int(row.unpriced)
            unpriced += int(row.unpriced)
            fallbacks += int(row.fallbacks)
            by_model.append(
                {
                    "model_alias": str(row.model_alias),
                    "calls": calls,
                    "cost_usd": spend,
                    "unpriced_calls": int(row.unpriced),
                    "fallback_calls": int(row.fallbacks),
                }
            )
        return GatewaySpendSummary(
            engagement_id=engagement_id,
            window_hours=window_hours,
            total_cost_usd=total,
            priced_call_count=priced,
            unpriced_call_count=unpriced,
            fallback_call_count=fallbacks,
            # The hard cap lives in the agent orchestrator's per-engagement
            # AI config, not in the API database — the catalog reports spend
            # and the gateway enforces the cap on every call.
            daily_budget_usd=None,
            by_model=by_model,
        )

    async def xero_sync_runs(self, *, engagement_id: str, limit: int) -> list[dict[str, object]]:
        result = await self._session.execute(
            text(
                "SELECT id, status, trigger, error, started_at, finished_at "
                "FROM xero_sync.sync_runs WHERE engagement_id = :eid "
                "ORDER BY started_at DESC NULLS LAST LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": limit},
        )
        return [
            {
                "id": str(row.id),
                "job_id": None,
                "kind": "xero_sync",
                "status": str(row.status),
                "attempt": 1,
                "duration_ms": (
                    int((row.finished_at - row.started_at).total_seconds() * 1000)
                    if row.started_at and row.finished_at
                    else None
                ),
                "error": row.error,
                "alert_sent": False,
                "started_at": row.started_at,
            }
            for row in result.all()
        ]

    async def monitoring_runs(self, *, engagement_id: str, limit: int) -> list[dict[str, object]]:
        result = await self._session.execute(
            text(
                "SELECT id, status, error, started_at, finished_at, "
                "jsonb_array_length(new_anomaly_ids) AS new_anomalies "
                "FROM xero_sync.monitoring_runs WHERE engagement_id = :eid "
                "ORDER BY started_at DESC NULLS LAST LIMIT :limit"
            ),
            {"eid": engagement_id, "limit": limit},
        )
        return [
            {
                "id": str(row.id),
                "job_id": None,
                "kind": "monitoring",
                "status": str(row.status),
                "attempt": 1,
                "duration_ms": (
                    int((row.finished_at - row.started_at).total_seconds() * 1000)
                    if row.started_at and row.finished_at
                    else None
                ),
                "error": row.error,
                "alert_sent": False,
                "started_at": row.started_at,
                "new_anomalies": int(row.new_anomalies or 0),
            }
            for row in result.all()
        ]

    async def run_ask_template(
        self, *, engagement_id: str, sql: str, params: dict[str, object]
    ) -> tuple[list[str], list[dict[str, object]]]:
        """Runs one governed ask template. The SQL comes only from
        ``catalog.domain.ask_templates`` — a fixed, code-reviewed SELECT.
        Anything else is refused before it reaches the database."""
        cleaned = sql.strip()
        if not cleaned.upper().startswith("SELECT") or ";" in cleaned:
            raise ValueError("Only a single fixed SELECT template may run here.")
        bound = {"engagement_id": engagement_id, **params}
        result = await self._session.execute(text(cleaned), bound)
        columns = list(result.keys())
        rows = [
            {name: _jsonable(value) for name, value in zip(columns, row, strict=True)}
            for row in result.all()
        ]
        return columns, rows
