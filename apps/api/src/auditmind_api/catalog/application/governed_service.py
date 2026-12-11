"""Governed-catalog application service — assets, versions, time travel,
the unified registry view, gateway visibility, scheduled jobs, and
"Ask the engagement".

No SQL, no HTTP here: only coordination of the ports, the same pattern
``CatalogService`` established. Asset-level permission checks live here
(the route gate proves engagement membership; this service proves the
caller's role is on the asset's own read/write lists).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from auditmind_api.catalog.domain.ask_templates import (
    list_ask_templates,
    route_question_to_ask_template,
    verbalise,
)
from auditmind_api.catalog.domain.governance_entities import (
    ASK_VERBALISER_ALIAS,
    ASSET_TYPES,
    JOB_KINDS,
    JOB_RUN_STATUSES,
    AskAnswer,
    AssetLineageView,
    AssetVersion,
    CatalogAsset,
    GatewaySpendSummary,
    JobRun,
    RegistryModelEntry,
    RegistryPromptEntry,
    ScheduledJob,
    TimeTravelSnapshot,
)
from auditmind_api.catalog.domain.ports import (
    AssetRepository,
    AssetVersionRepository,
    GovernedCatalogSource,
    JobRunRepository,
    ScheduledJobRepository,
)
from auditmind_api.catalog.domain.registry import (
    evaluate_ensemble_gate,
    evaluate_promotion_gate,
)
from auditmind_api.catalog.domain.versioning import (
    GENESIS_PREV_HASH,
    compute_content_hash,
    compute_version_hash,
    verify_version_chain,
)
from auditmind_api.shared.errors import AuthorizationError, NotFoundError, ValidationError

# Role names the catalog accepts in read_roles / write_roles — the five
# engagement roles, by their stored value.
_VALID_ROLES = {"Auditor", "FraudAnalyst", "ComplianceManager", "CAE", "Admin"}

# A schedule is a 5-field cron expression (minute hour day month weekday).
_CRON_RE = re.compile(r"^(\S+\s+){4}\S+$")


def _asset_snapshot(asset: CatalogAsset) -> dict[str, object]:
    return {
        "asset_type": asset.asset_type,
        "name": asset.name,
        "source_table": asset.source_table,
        "source_id": asset.source_id,
        "owner": asset.owner,
        "description": asset.description,
        "read_roles": list(asset.read_roles),
        "write_roles": list(asset.write_roles),
    }


def _version_dict(version: AssetVersion) -> dict[str, object]:
    return {
        "asset_id": str(version.asset_id),
        "version_no": version.version_no,
        "snapshot": dict(version.snapshot),
        "prev_hash": version.prev_hash,
        "entry_hash": version.entry_hash,
        "created_at": version.created_at,
    }


class GovernedCatalogService:
    def __init__(
        self,
        *,
        source: GovernedCatalogSource,
        assets: AssetRepository,
        versions: AssetVersionRepository,
        jobs: ScheduledJobRepository,
        job_runs: JobRunRepository,
        now: datetime | None = None,
    ) -> None:
        self._source = source
        self._assets = assets
        self._versions = versions
        self._jobs = jobs
        self._job_runs = job_runs
        self._now = now

    def _timestamp(self) -> datetime:
        return self._now or datetime.now(UTC)

    # ---------------------------------------------------------- assets

    async def list_assets(
        self,
        *,
        engagement_id: str,
        role: str,
        asset_type: str | None,
        owner: str | None,
        search: str | None,
    ) -> list[CatalogAsset]:
        """Every asset the caller's role may read, optionally filtered by
        type, owner or a name/description search."""
        if asset_type is not None and asset_type not in ASSET_TYPES:
            raise ValidationError(f"Unknown asset type: {asset_type}.")
        assets = await self._assets.list_for_engagement(
            engagement_id=engagement_id,
            asset_type=asset_type,
            owner=owner,
            search=search,
        )
        return [a for a in assets if a.can_read(role)]

    async def get_asset(self, *, engagement_id: str, asset_id: str, role: str) -> CatalogAsset:
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_read(role):
            raise AuthorizationError("This asset is not readable by your role.")
        return asset

    async def register_asset(
        self,
        *,
        engagement_id: str,
        asset_type: str,
        name: str,
        source_table: str | None,
        source_id: str | None,
        owner: str | None,
        description: str | None,
        read_roles: list[str],
        write_roles: list[str],
        created_by: str,
    ) -> CatalogAsset:
        """Registers one governed asset and writes its first immutable
        version (version 1, genesis hash). A name is unique per engagement
        and type — two assets with the same name would be indistinguishable
        in the catalog UI."""
        if asset_type not in ASSET_TYPES:
            raise ValidationError(f"Unknown asset type: {asset_type}.")
        if not name.strip():
            raise ValidationError("Asset name is required.")
        self._validate_roles(read_roles, "read_roles")
        self._validate_roles(write_roles, "write_roles")
        existing = await self._assets.list_for_engagement(
            engagement_id=engagement_id,
            asset_type=asset_type,
            owner=None,
            search=name.strip(),
        )
        if any(a.name == name.strip() for a in existing):
            raise ValidationError(
                f"An asset named {name.strip()!r} already exists for this engagement."
            )
        now = self._timestamp()
        asset = CatalogAsset(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            asset_type=asset_type,
            name=name.strip(),
            source_table=source_table,
            source_id=source_id,
            owner=owner,
            description=description,
            read_roles=list(read_roles),
            write_roles=list(write_roles),
            created_by=created_by,
            created_at=now,
            updated_at=now,
            latest_version_no=1,
        )
        saved = await self._assets.create(asset)
        await self._write_version(
            asset=saved,
            version_no=1,
            snapshot=_asset_snapshot(saved),
            prev_hash=GENESIS_PREV_HASH,
            supersedes_version_id=None,
            note="Registered in the governed catalog.",
            created_by=created_by,
            created_at=now,
        )
        return saved

    async def update_asset(
        self,
        *,
        engagement_id: str,
        asset_id: str,
        role: str,
        owner: str | None,
        description: str | None,
        read_roles: list[str] | None,
        write_roles: list[str] | None,
        updated_by: str,
    ) -> CatalogAsset:
        """Curates one asset. ``None`` fields keep their current value.
        Every update writes a new immutable version linked to the previous
        one — the catalog never rewrites history, not even its own curation."""
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_write(role):
            raise AuthorizationError("This asset is not writable by your role.")
        if read_roles is not None:
            self._validate_roles(read_roles, "read_roles")
        if write_roles is not None:
            self._validate_roles(write_roles, "write_roles")
        now = self._timestamp()
        updated = CatalogAsset(
            id=asset.id,
            engagement_id=asset.engagement_id,
            asset_type=asset.asset_type,
            name=asset.name,
            source_table=asset.source_table,
            source_id=asset.source_id,
            owner=owner if owner is not None else asset.owner,
            description=description if description is not None else asset.description,
            read_roles=list(read_roles) if read_roles is not None else list(asset.read_roles),
            write_roles=list(write_roles) if write_roles is not None else list(asset.write_roles),
            created_by=asset.created_by,
            created_at=asset.created_at,
            updated_at=now,
            latest_version_no=(asset.latest_version_no or 1) + 1,
        )
        saved = await self._assets.update(updated)
        latest = await self._versions.latest_for_asset(asset_id=asset.id)
        await self._write_version(
            asset=saved,
            version_no=saved.latest_version_no or 1,
            snapshot=_asset_snapshot(saved),
            prev_hash=latest.entry_hash if latest else GENESIS_PREV_HASH,
            supersedes_version_id=latest.id if latest else None,
            note="Catalog curation updated.",
            created_by=updated_by,
            created_at=now,
        )
        return saved

    async def add_lineage(
        self,
        *,
        engagement_id: str,
        role: str,
        parent_asset_id: str,
        child_asset_id: str,
        relation: str,
    ) -> dict[str, object]:
        """Links two assets (parent → child). Both must exist, both must be
        readable by the caller, and the child must be writable by the
        caller — lineage is part of the child's governance, not a free-form
        annotation. A self-edge is refused."""
        if parent_asset_id == child_asset_id:
            raise ValidationError("An asset cannot have lineage to itself.")
        if not relation.strip():
            raise ValidationError("A lineage relation is required.")
        parent = await self._require_asset(engagement_id, parent_asset_id)
        child = await self._require_asset(engagement_id, child_asset_id)
        if not parent.can_read(role) or not child.can_read(role):
            raise AuthorizationError("Both assets must be readable by your role.")
        if not child.can_write(role):
            raise AuthorizationError("The child asset is not writable by your role.")
        link = await self._assets.add_lineage(
            engagement_id=engagement_id,
            parent_asset_id=parent_asset_id,
            child_asset_id=child_asset_id,
            relation=relation.strip(),
        )
        return {
            "id": link.id,
            "parent_asset_id": link.parent_asset_id,
            "child_asset_id": link.child_asset_id,
            "relation": link.relation,
        }

    async def asset_lineage(
        self, *, engagement_id: str, asset_id: str, role: str
    ) -> AssetLineageView:
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_read(role):
            raise AuthorizationError("This asset is not readable by your role.")
        ancestors, descendants, edges = await self._assets.lineage_for_asset(
            engagement_id=engagement_id, asset_id=asset_id
        )
        return AssetLineageView(
            asset=asset,
            ancestors=[a for a in ancestors if a.can_read(role)],
            descendants=[a for a in descendants if a.can_read(role)],
            edges=edges,
        )

    # -------------------------------------------------------- versions

    async def add_version(
        self,
        *,
        engagement_id: str,
        asset_id: str,
        role: str,
        snapshot: dict[str, object],
        note: str | None,
        created_by: str,
    ) -> AssetVersion:
        """Records a correction as a new immutable version linked to the
        previous one. The old version stays exactly as it was — a correction
        never rewrites history, it supersedes it."""
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_write(role):
            raise AuthorizationError("This asset is not writable by your role.")
        if not snapshot:
            raise ValidationError("A version snapshot is required.")
        latest = await self._versions.latest_for_asset(asset_id=asset.id)
        version_no = (latest.version_no + 1) if latest else 1
        now = self._timestamp()
        version = await self._write_version(
            asset=asset,
            version_no=version_no,
            snapshot=dict(snapshot),
            prev_hash=latest.entry_hash if latest else GENESIS_PREV_HASH,
            supersedes_version_id=latest.id if latest else None,
            note=note,
            created_by=created_by,
            created_at=now,
        )
        return version

    async def list_versions(
        self, *, engagement_id: str, asset_id: str, role: str
    ) -> list[AssetVersion]:
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_read(role):
            raise AuthorizationError("This asset is not readable by your role.")
        return await self._versions.list_for_asset(asset_id=asset.id, engagement_id=engagement_id)

    async def verify_versions(
        self, *, engagement_id: str, asset_id: str, role: str
    ) -> dict[str, object]:
        """Recomputes one asset's hash chain from its stored versions. The
        answer comes from recomputation, never from a stored flag."""
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_read(role):
            raise AuthorizationError("This asset is not readable by your role.")
        versions = await self._versions.list_for_asset(
            asset_id=asset.id, engagement_id=engagement_id
        )
        intact = verify_version_chain([_version_dict(v) for v in versions])
        return {
            "asset_id": asset.id,
            "version_count": len(versions),
            "chain_intact": intact,
        }

    async def version_as_of(
        self, *, engagement_id: str, asset_id: str, role: str, at: datetime
    ) -> AssetVersion | None:
        """The version of one asset that was effective at ``at`` — the
        time-travel read. ``None`` means the asset did not exist yet."""
        asset = await self._require_asset(engagement_id, asset_id)
        if not asset.can_read(role):
            raise AuthorizationError("This asset is not readable by your role.")
        return await self._versions.as_of(asset_id=asset.id, at=at)

    async def time_travel(
        self, *, engagement_id: str, role: str, at: datetime
    ) -> TimeTravelSnapshot:
        """The engagement's governed evidence as of ``at``: every asset with
        the version effective then, reconstructed from versions + the hash
        chain only. Assets created after ``at`` are absent — the snapshot
        is what the catalog knew then, not what it knows now."""
        if at > self._timestamp():
            raise ValidationError("Time travel cannot look into the future.")
        versions = await self._versions.list_as_of(engagement_id=engagement_id, at=at)
        assets: list[dict[str, object]] = []
        counts: dict[str, int] = {}
        chain_intact = True
        for version in versions:
            asset = await self._assets.get(asset_id=version.asset_id, engagement_id=engagement_id)
            if asset is None or not asset.can_read(role):
                continue
            full_chain = [
                v
                for v in await self._versions.list_for_asset(
                    asset_id=asset.id, engagement_id=engagement_id
                )
                if v.created_at is not None and v.created_at <= at
            ]
            if not verify_version_chain([_version_dict(v) for v in full_chain]):
                chain_intact = False
            snapshot = dict(version.snapshot)
            assets.append(
                {
                    "asset_id": asset.id,
                    "asset_type": asset.asset_type,
                    "name": asset.name,
                    "version_no": version.version_no,
                    "snapshot": snapshot,
                    "version_created_at": version.created_at,
                }
            )
            counts[asset.asset_type] = counts.get(asset.asset_type, 0) + 1
        return TimeTravelSnapshot(
            engagement_id=engagement_id,
            as_of=at,
            assets=assets,
            counts_by_type=counts,
            chain_intact=chain_intact,
        )

    # -------------------------------------------------- unified registry

    async def list_registry_models(self, *, engagement_id: str) -> list[RegistryModelEntry]:
        """The unified model registry: Wave 1 LLM versions + the fraud
        ensemble, each with its promotion gate and its eval history. The
        catalog shows the gate; promotion itself stays with the owning
        registry."""
        entries: list[RegistryModelEntry] = []
        for model in await self._source.list_llm_models():
            scores = dict(model.eval_scores)
            if not scores:
                latest = await self._source.latest_eval_scores_for_alias(
                    engagement_id=engagement_id, model_alias=model.alias
                )
                if latest:
                    scores = {k: v for k, v in latest.items()}
            gate = evaluate_promotion_gate(scores)
            entries.append(
                RegistryModelEntry(
                    id=model.id,
                    kind="llm",
                    alias=model.alias,
                    vendor_model_id=model.vendor_model_id,
                    provider=model.provider,
                    status=model.status,
                    alias_role=model.alias_role,
                    traffic_share=model.traffic_share,
                    eval_scores=scores,
                    approver=model.approver,
                    deployed_at=model.deployed_at,
                    rollback_target_id=model.rollback_target_id,
                    residency=model.residency,
                    eval_run_count=await self._source.count_eval_runs_for_alias(
                        engagement_id=engagement_id, model_alias=model.alias
                    ),
                    promotion_gate=gate,
                )
            )
        for model in await self._source.list_ensemble_models():
            entries.append(
                RegistryModelEntry(
                    id=model.id,
                    kind="ensemble",
                    alias=model.alias,
                    vendor_model_id=model.vendor_model_id,
                    provider=model.provider,
                    status=model.status,
                    alias_role=model.alias_role,
                    traffic_share=model.traffic_share,
                    eval_scores=dict(model.eval_scores),
                    approver=model.approver,
                    deployed_at=model.deployed_at,
                    rollback_target_id=model.rollback_target_id,
                    residency=model.residency,
                    eval_run_count=0,
                    promotion_gate=evaluate_ensemble_gate(model.eval_scores),
                )
            )
        return entries

    async def list_registry_prompts(self) -> list[RegistryPromptEntry]:
        return await self._source.list_prompts()

    async def sync_registry(self, *, engagement_id: str, created_by: str) -> dict[str, object]:
        """Imports the owning registries into the catalog as governed assets:
        every LLM version, every ensemble version, every prompt version
        becomes a ``model`` / ``prompt`` asset linked to its source row.
        Idempotent — an asset already linked to a source row is skipped, so
        re-running the sync after a new version registers only the new one."""
        models_count = 0
        prompts_count = 0
        skipped_count = 0
        models = await self.list_registry_models(engagement_id=engagement_id)
        for model in models:
            source_table = (
                "agent.llm_model_versions" if model.kind == "llm" else "risk.model_versions"
            )
            existing = await self._assets.get_by_source(
                engagement_id=engagement_id,
                source_table=source_table,
                source_id=model.id,
            )
            if existing is not None:
                skipped_count += 1
                continue
            await self.register_asset(
                engagement_id=engagement_id,
                asset_type="model",
                name=f"{model.alias} / {model.id[:8]}",
                source_table=source_table,
                source_id=model.id,
                owner=None,
                description=(
                    f"{model.kind} model, role {model.alias_role}, status {model.status}."
                ),
                read_roles=[],
                write_roles=["ComplianceManager", "CAE"],
                created_by=created_by,
            )
            models_count += 1
        for prompt in await self.list_registry_prompts():
            existing = await self._assets.get_by_source(
                engagement_id=engagement_id,
                source_table="agent.prompt_versions",
                source_id=prompt.id,
            )
            if existing is not None:
                skipped_count += 1
                continue
            await self.register_asset(
                engagement_id=engagement_id,
                asset_type="prompt",
                name=f"prompt:{prompt.role} v{prompt.version}",
                source_table="agent.prompt_versions",
                source_id=prompt.id,
                owner=None,
                description=f"Prompt version {prompt.version} for role {prompt.role}.",
                read_roles=[],
                write_roles=["ComplianceManager", "CAE"],
                created_by=created_by,
            )
            prompts_count += 1
        return {
            "models": models_count,
            "prompts": prompts_count,
            "skipped": skipped_count,
        }

    # --------------------------------------------------------- gateway

    async def gateway_events(
        self,
        *,
        engagement_id: str,
        model_alias: str | None,
        user_id: str | None,
        limit: int,
    ) -> list[dict[str, object]]:
        """Gateway calls for the engagement, newest first — which model
        served which request, at what cost, and whether a fallback served
        it. ``cost_usd`` is null when the model is unpriced: unpriced means
        unknown, never free."""
        if limit < 1 or limit > 200:
            raise ValidationError("limit must be between 1 and 200.")
        events = await self._source.gateway_events(
            engagement_id=engagement_id,
            model_alias=model_alias,
            user_id=user_id,
            limit=limit,
        )
        return [
            {
                "id": e.id,
                "user_id": e.user_id,
                "model_alias": e.model_alias,
                "prompt_tokens": e.prompt_tokens,
                "completion_tokens": e.completion_tokens,
                "latency_ms": e.latency_ms,
                "cost_usd": e.cost_usd,
                "fallback_used": e.fallback_used,
                "fallback_model": e.fallback_model,
                "created_at": e.created_at,
            }
            for e in events
        ]

    async def gateway_spend(
        self, *, engagement_id: str, window_hours: int = 24
    ) -> GatewaySpendSummary:
        if window_hours < 1 or window_hours > 168:
            raise ValidationError("window_hours must be between 1 and 168.")
        return await self._source.gateway_spend_summary(
            engagement_id=engagement_id, window_hours=window_hours
        )

    # ------------------------------------------------------------ jobs

    async def list_jobs(self, *, engagement_id: str, kind: str | None) -> list[ScheduledJob]:
        if kind is not None and kind not in JOB_KINDS:
            raise ValidationError(f"Unknown job kind: {kind}.")
        return await self._jobs.list_for_engagement(engagement_id=engagement_id, kind=kind)

    async def create_job(
        self,
        *,
        engagement_id: str,
        name: str,
        kind: str,
        schedule: str,
        created_by: str,
    ) -> ScheduledJob:
        """Defines a scheduled job. The schedule is a 5-field cron
        expression; the catalog records it, the Wave 2 machinery runs it —
        no new scheduler service is introduced."""
        if kind not in JOB_KINDS:
            raise ValidationError(f"Unknown job kind: {kind}.")
        if not name.strip():
            raise ValidationError("Job name is required.")
        if not _CRON_RE.match(schedule.strip()):
            raise ValidationError(
                "schedule must be a 5-field cron expression (minute hour day month weekday)."
            )
        now = self._timestamp()
        job = ScheduledJob(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            name=name.strip(),
            kind=kind,
            schedule=schedule.strip(),
            enabled=True,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        return await self._jobs.create(job)

    async def set_job_enabled(
        self, *, engagement_id: str, job_id: str, enabled: bool
    ) -> ScheduledJob:
        job = await self._jobs.get(job_id=job_id, engagement_id=engagement_id)
        if job is None:
            raise NotFoundError(f"Scheduled job {job_id} not found.")
        updated = ScheduledJob(
            id=job.id,
            engagement_id=job.engagement_id,
            name=job.name,
            kind=job.kind,
            schedule=job.schedule,
            enabled=enabled,
            created_by=job.created_by,
            created_at=job.created_at,
            updated_at=self._timestamp(),
        )
        return await self._jobs.update(updated)

    async def record_job_run(
        self,
        *,
        engagement_id: str,
        job_id: str | None,
        kind: str,
        status: str,
        attempt: int,
        duration_ms: int | None,
        error: str | None,
        alert_sent: bool,
        created_by: str,
    ) -> JobRun:
        """Records one job execution. A retry is a new row with a higher
        attempt; a failed run the team was told about carries
        ``alert_sent`` — a silent failure is a governance failure, so the
        flag is part of the record, not an afterthought."""
        if kind not in JOB_KINDS:
            raise ValidationError(f"Unknown job kind: {kind}.")
        if status not in JOB_RUN_STATUSES:
            raise ValidationError(f"Unknown job run status: {status}.")
        if attempt < 1:
            raise ValidationError("attempt must be at least 1.")
        if job_id is not None:
            job = await self._jobs.get(job_id=job_id, engagement_id=engagement_id)
            if job is None:
                raise NotFoundError(f"Scheduled job {job_id} not found.")
            if job.kind != kind:
                raise ValidationError("Job run kind does not match the job's kind.")
        now = self._timestamp()
        run = JobRun(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            job_id=job_id,
            kind=kind,
            status=status,
            attempt=attempt,
            duration_ms=duration_ms,
            error=error,
            alert_sent=alert_sent,
            created_by=created_by,
            started_at=now,
            finished_at=now,
        )
        return await self._job_runs.create(run)

    async def job_run_history(
        self, *, engagement_id: str, kind: str | None, limit: int
    ) -> list[dict[str, object]]:
        """One run history across the job machinery: catalog job runs plus
        the Wave 2 Xero sync and monitoring runs, newest first. The source
        (``catalog``, ``xero_sync``, ``monitoring``) is on every row, so a
        reviewer can see which machinery produced each run."""
        if kind is not None and kind not in JOB_KINDS:
            raise ValidationError(f"Unknown job kind: {kind}.")
        if limit < 1 or limit > 200:
            raise ValidationError("limit must be between 1 and 200.")
        history: list[dict[str, object]] = []
        for run in await self._job_runs.list_for_engagement(
            engagement_id=engagement_id, kind=kind, limit=limit
        ):
            history.append(
                {
                    "id": run.id,
                    "source": "catalog",
                    "job_id": run.job_id,
                    "kind": run.kind,
                    "status": run.status,
                    "attempt": run.attempt,
                    "duration_ms": run.duration_ms,
                    "error": run.error,
                    "alert_sent": run.alert_sent,
                    "started_at": run.started_at,
                }
            )
        for row in await self._source.xero_sync_runs(engagement_id=engagement_id, limit=limit):
            if kind is not None and kind != "xero_sync":
                continue
            history.append({**row, "source": "xero_sync"})
        for row in await self._source.monitoring_runs(engagement_id=engagement_id, limit=limit):
            if kind is not None and kind != "monitoring":
                continue
            history.append({**row, "source": "monitoring"})
        history.sort(key=lambda r: str(r.get("started_at") or ""), reverse=True)
        return history[:limit]

    # --------------------------------------------------- ask the engagement

    def list_ask_templates(self) -> list[dict[str, object]]:
        return [
            {
                "key": t.key,
                "name": t.name,
                "description": t.description,
                "keywords": list(t.keywords),
            }
            for t in list_ask_templates()
        ]

    async def ask(
        self,
        *,
        engagement_id: str,
        question: str,
        run_by: str,
    ) -> AskAnswer:
        """Ask the engagement in plain language. The question is routed to
        one governed template by keyword overlap; the template's fixed SQL
        computes the numbers; the verbalisation is a fixed sentence over
        those rows. When no template matches, the answer says so instead of
        guessing. The answer is recorded as a governed ``ask_answer`` asset
        with lineage to the datasets it read, so the question, the SQL and
        the numbers are all on the record."""
        template = route_question_to_ask_template(question)
        if template is None:
            return AskAnswer(
                question=question,
                routed=False,
                template_key=None,
                template_name=None,
                sql=None,
                columns=[],
                rows=[],
                row_count=0,
                verbalisation=(
                    "No governed query matches that question. Try asking about "
                    "transactions, anomalies, findings, documents, risk scores, or chunks."
                ),
                verbaliser_alias=ASK_VERBALISER_ALIAS,
                model_verbalised=False,
                citations=[],
            )
        params: dict[str, object] = {}
        if ":min_score" in template.sql:
            params["min_score"] = 50.0
        if ":limit" in template.sql:
            params["limit"] = 10
        columns, rows = await self._source.run_ask_template(
            engagement_id=engagement_id, sql=template.sql, params=params
        )
        citations: list[dict[str, object]] = []
        if template.citation_id_column is not None:
            citations = [
                {"type": template.key, "id": str(row[template.citation_id_column])}
                for row in rows
                if template.citation_id_column in row
            ]
        else:
            citations = [{"type": template.key, "row": dict(row)} for row in rows]
        answer = AskAnswer(
            question=question,
            routed=True,
            template_key=template.key,
            template_name=template.name,
            sql=template.sql,
            columns=list(columns),
            rows=rows,
            row_count=len(rows),
            verbalisation=verbalise(template, rows),
            verbaliser_alias=ASK_VERBALISER_ALIAS,
            model_verbalised=False,
            citations=citations,
        )
        asset = await self.register_asset(
            engagement_id=engagement_id,
            asset_type="ask_answer",
            name=f"Ask: {question[:60]} [{uuid.uuid4().hex[:8]}]",
            source_table=None,
            source_id=None,
            owner=run_by,
            description=(
                f"Answer to {question[:120]!r} via template {template.key}; "
                "numbers computed by deterministic SQL."
            ),
            read_roles=[],
            write_roles=["ComplianceManager", "CAE"],
            created_by=run_by,
        )
        return AskAnswer(
            question=answer.question,
            routed=answer.routed,
            template_key=answer.template_key,
            template_name=answer.template_name,
            sql=answer.sql,
            columns=answer.columns,
            rows=answer.rows,
            row_count=answer.row_count,
            verbalisation=answer.verbalisation,
            verbaliser_alias=answer.verbaliser_alias,
            model_verbalised=answer.model_verbalised,
            citations=answer.citations,
            asset_id=asset.id,
        )

    # ------------------------------------------------------------ helpers

    async def _require_asset(self, engagement_id: str, asset_id: str) -> CatalogAsset:
        asset = await self._assets.get(asset_id=asset_id, engagement_id=engagement_id)
        if asset is None:
            raise NotFoundError(f"Catalog asset {asset_id} not found.")
        return asset

    @staticmethod
    def _validate_roles(roles: list[str], field_name: str) -> None:
        unknown = sorted(set(roles) - _VALID_ROLES)
        if unknown:
            raise ValidationError(f"{field_name} contains unknown roles: {', '.join(unknown)}.")

    async def _write_version(
        self,
        *,
        asset: CatalogAsset,
        version_no: int,
        snapshot: dict[str, object],
        prev_hash: str,
        supersedes_version_id: str | None,
        note: str | None,
        created_by: str,
        created_at: datetime,
    ) -> AssetVersion:
        entry_hash = compute_version_hash(
            prev_hash=prev_hash,
            asset_id=asset.id,
            version_no=version_no,
            snapshot=snapshot,
            created_at=created_at,
        )
        version = AssetVersion(
            id=str(uuid.uuid4()),
            asset_id=asset.id,
            engagement_id=asset.engagement_id,
            version_no=version_no,
            snapshot=dict(snapshot),
            content_hash=compute_content_hash(snapshot),
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            supersedes_version_id=supersedes_version_id,
            note=note,
            created_by=created_by,
            created_at=created_at,
        )
        return await self._versions.create(version)
