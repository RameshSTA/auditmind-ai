"""Unit tests for Wave 6 — governed evidence + model catalog. All against
in-memory fakes, no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from auditmind_api.catalog.application.governed_service import GovernedCatalogService
from auditmind_api.catalog.domain.ask_templates import route_question_to_ask_template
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

_ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
_USER = "33333333-3333-3333-3333-333333333333"
_T1 = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)
_T2 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


# ------------------------------------------------------------------ fakes


class FakeGovernedSource:
    def __init__(self) -> None:
        self.llm_models: list[RegistryModelEntry] = [
            RegistryModelEntry(
                id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                kind="llm",
                alias="audit-primary",
                vendor_model_id="claude-sonnet-5-5",
                provider="anthropic",
                status="prod",
                alias_role="champion",
                traffic_share=100,
                eval_scores={
                    "citation_precision": 0.92,
                    "citation_recall": 0.88,
                    "abstention_rate": 0.95,
                    "cost_per_task_usd": 0.42,
                    "latency_p95_ms": 12000.0,
                    "canary_cases": 2,
                },
                approver="approver-1",
                eval_run_count=0,
            )
        ]
        self.ensemble_models: list[RegistryModelEntry] = [
            RegistryModelEntry(
                id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                kind="ensemble",
                alias="fraud-ensemble v3",
                vendor_model_id=None,
                provider="auditmind-ensemble",
                status="prod",
                alias_role="champion",
                traffic_share=100,
                eval_scores={},
                eval_run_count=0,
            )
        ]
        self.prompts: list[RegistryPromptEntry] = [
            RegistryPromptEntry(
                id="cccccccc-cccc-cccc-cccc-cccccccccccc",
                role="finding_draft",
                version=2,
                model_alias="audit-primary",
                status="active",
            )
        ]
        self.eval_counts = {"audit-primary": 3}
        self.latest_scores: dict[str, dict[str, object]] = {}
        self.gateway_event_rows: list[GatewayEvent] = [
            GatewayEvent(
                id="e1",
                engagement_id=_ENGAGEMENT,
                user_id=_USER,
                model_alias="audit-primary",
                prompt_tokens=100,
                completion_tokens=50,
                latency_ms=1200.0,
                cost_usd=0.01,
                fallback_used=False,
                fallback_model=None,
                created_at=_T2,
            )
        ]
        self.xero_run_rows = [
            {
                "id": "x1",
                "job_id": None,
                "kind": "xero_sync",
                "status": "succeeded",
                "attempt": 1,
                "duration_ms": 5000,
                "error": None,
                "alert_sent": False,
                "started_at": _T2 - timedelta(hours=2),
            }
        ]
        self.monitoring_run_rows: list[dict[str, object]] = []

    async def list_llm_models(self) -> list[RegistryModelEntry]:
        return list(self.llm_models)

    async def list_ensemble_models(self) -> list[RegistryModelEntry]:
        return list(self.ensemble_models)

    async def list_prompts(self) -> list[RegistryPromptEntry]:
        return list(self.prompts)

    async def count_eval_runs_for_alias(self, *, engagement_id: str, model_alias: str) -> int:
        return self.eval_counts.get(model_alias, 0)

    async def latest_eval_scores_for_alias(
        self, *, engagement_id: str, model_alias: str
    ) -> dict[str, object] | None:
        return self.latest_scores.get(model_alias)

    async def gateway_events(
        self, *, engagement_id: str, model_alias: str | None, user_id: str | None, limit: int
    ) -> list[GatewayEvent]:
        events = [e for e in self.gateway_event_rows if e.engagement_id == engagement_id]
        if model_alias is not None:
            events = [e for e in events if e.model_alias == model_alias]
        return events[:limit]

    async def gateway_spend_summary(
        self, *, engagement_id: str, window_hours: int
    ) -> GatewaySpendSummary:
        return GatewaySpendSummary(
            engagement_id=engagement_id,
            window_hours=window_hours,
            total_cost_usd=0.01,
            priced_call_count=1,
            unpriced_call_count=0,
            fallback_call_count=0,
            daily_budget_usd=None,
            by_model=[{"model_alias": "audit-primary", "calls": 1, "cost_usd": 0.01}],
        )

    async def xero_sync_runs(self, *, engagement_id: str, limit: int) -> list[dict[str, object]]:
        return list(self.xero_run_rows)[:limit]

    async def monitoring_runs(self, *, engagement_id: str, limit: int) -> list[dict[str, object]]:
        return list(self.monitoring_run_rows)[:limit]

    async def run_ask_template(
        self, *, engagement_id: str, sql: str, params: dict[str, object]
    ) -> tuple[list[str], list[dict[str, object]]]:
        if "reporting.findings" in sql:
            return ["status", "severity", "finding_count"], [
                {"status": "confirmed", "severity": "high", "finding_count": 2},
                {"status": "draft", "severity": "medium", "finding_count": 1},
            ]
        if "ingestion.documents" in sql:
            return ["status", "document_count"], [{"status": "parsed", "document_count": 5}]
        return ["status", "finding_count"], []


class FakeAssetRepository:
    def __init__(self) -> None:
        self.assets: dict[str, CatalogAsset] = {}
        self.edges: list[AssetLineageLink] = []

    async def get(self, *, asset_id: str, engagement_id: str) -> CatalogAsset | None:
        asset = self.assets.get(asset_id)
        return asset if asset and asset.engagement_id == engagement_id else None

    async def get_by_source(
        self, *, engagement_id: str, source_table: str, source_id: str
    ) -> CatalogAsset | None:
        for asset in self.assets.values():
            if (
                asset.engagement_id == engagement_id
                and asset.source_table == source_table
                and asset.source_id == source_id
            ):
                return asset
        return None

    async def list_for_engagement(
        self,
        *,
        engagement_id: str,
        asset_type: str | None,
        owner: str | None,
        search: str | None,
    ) -> list[CatalogAsset]:
        out = [a for a in self.assets.values() if a.engagement_id == engagement_id]
        if asset_type is not None:
            out = [a for a in out if a.asset_type == asset_type]
        if owner is not None:
            out = [a for a in out if a.owner == owner]
        if search:
            lowered = search.lower()
            out = [
                a
                for a in out
                if lowered in a.name.lower() or (a.description or "").lower().find(lowered) >= 0
            ]
        return sorted(out, key=lambda a: a.name)

    async def create(self, asset: CatalogAsset) -> CatalogAsset:
        self.assets[asset.id] = asset
        return asset

    async def update(self, asset: CatalogAsset) -> CatalogAsset:
        self.assets[asset.id] = asset
        return asset

    async def add_lineage(
        self,
        *,
        engagement_id: str,
        parent_asset_id: str,
        child_asset_id: str,
        relation: str,
    ) -> AssetLineageLink:
        link = AssetLineageLink(
            id=f"link-{len(self.edges)}",
            engagement_id=engagement_id,
            parent_asset_id=parent_asset_id,
            child_asset_id=child_asset_id,
            relation=relation,
        )
        self.edges.append(link)
        return link

    async def lineage_for_asset(
        self, *, engagement_id: str, asset_id: str
    ) -> tuple[list[CatalogAsset], list[CatalogAsset], list[AssetLineageLink]]:
        parents = {e.parent_asset_id for e in self.edges if e.child_asset_id == asset_id}
        children = {e.child_asset_id for e in self.edges if e.parent_asset_id == asset_id}
        return (
            [self.assets[i] for i in parents if i in self.assets],
            [self.assets[i] for i in children if i in self.assets],
            [
                e
                for e in self.edges
                if e.parent_asset_id == asset_id or e.child_asset_id == asset_id
            ],
        )


class FakeVersionRepository:
    def __init__(self) -> None:
        self.versions: list[AssetVersion] = []

    async def latest_for_asset(self, *, asset_id: str) -> AssetVersion | None:
        mine = [v for v in self.versions if v.asset_id == asset_id]
        return max(mine, key=lambda v: v.version_no) if mine else None

    async def list_for_asset(self, *, asset_id: str, engagement_id: str) -> list[AssetVersion]:
        return sorted(
            [v for v in self.versions if v.asset_id == asset_id],
            key=lambda v: v.version_no,
        )

    async def as_of(self, *, asset_id: str, at: datetime) -> AssetVersion | None:
        mine = [
            v
            for v in self.versions
            if v.asset_id == asset_id and v.created_at is not None and v.created_at <= at
        ]
        return max(mine, key=lambda v: v.version_no) if mine else None

    async def list_as_of(self, *, engagement_id: str, at: datetime) -> list[AssetVersion]:
        latest: dict[str, AssetVersion] = {}
        for version in self.versions:
            if version.engagement_id != engagement_id:
                continue
            if version.created_at is None or version.created_at > at:
                continue
            current = latest.get(version.asset_id)
            if current is None or version.version_no > current.version_no:
                latest[version.asset_id] = version
        return list(latest.values())

    async def create(self, version: AssetVersion) -> AssetVersion:
        self.versions.append(version)
        return version


class FakeJobRepository:
    def __init__(self) -> None:
        self.jobs: dict[str, ScheduledJob] = {}

    async def get(self, *, job_id: str, engagement_id: str) -> ScheduledJob | None:
        job = self.jobs.get(job_id)
        return job if job and job.engagement_id == engagement_id else None

    async def list_for_engagement(
        self, *, engagement_id: str, kind: str | None
    ) -> list[ScheduledJob]:
        out = [j for j in self.jobs.values() if j.engagement_id == engagement_id]
        return [j for j in out if kind is None or j.kind == kind]

    async def create(self, job: ScheduledJob) -> ScheduledJob:
        self.jobs[job.id] = job
        return job

    async def update(self, job: ScheduledJob) -> ScheduledJob:
        self.jobs[job.id] = job
        return job


class FakeJobRunRepository:
    def __init__(self) -> None:
        self.runs: list[JobRun] = []

    async def list_for_engagement(
        self, *, engagement_id: str, kind: str | None, limit: int
    ) -> list[JobRun]:
        out = [r for r in self.runs if r.engagement_id == engagement_id]
        if kind is not None:
            out = [r for r in out if r.kind == kind]
        return out[:limit]

    async def create(self, run: JobRun) -> JobRun:
        self.runs.append(run)
        return run


def _service(
    now: datetime | None = None,
) -> tuple[
    GovernedCatalogService,
    FakeGovernedSource,
    FakeAssetRepository,
    FakeVersionRepository,
    FakeJobRepository,
    FakeJobRunRepository,
]:
    source = FakeGovernedSource()
    assets = FakeAssetRepository()
    versions = FakeVersionRepository()
    jobs = FakeJobRepository()
    job_runs = FakeJobRunRepository()
    service = GovernedCatalogService(
        source=source,
        assets=assets,
        versions=versions,
        jobs=jobs,
        job_runs=job_runs,
        now=now or _T1,
    )
    return service, source, assets, versions, jobs, job_runs


async def _register(
    service: GovernedCatalogService, *, name: str = "Bank statements", asset_type: str = "document"
) -> CatalogAsset:
    return await service.register_asset(
        engagement_id=_ENGAGEMENT,
        asset_type=asset_type,
        name=name,
        source_table="ingestion.documents",
        source_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
        owner="owner-1",
        description="June bank statements.",
        read_roles=[],
        write_roles=["Auditor", "ComplianceManager"],
        created_by=_USER,
    )


# ---------------------------------------------------------- versioning


def test_content_hash_is_key_order_independent() -> None:
    assert compute_content_hash({"b": 1, "a": 2}) == compute_content_hash({"a": 2, "b": 1})
    assert compute_content_hash({"a": 1}) != compute_content_hash({"a": 2})


def test_version_chain_verifies_and_detects_tampering() -> None:
    first = {
        "prev_hash": GENESIS_PREV_HASH,
        "asset_id": "asset-1",
        "version_no": 1,
        "snapshot": {"name": "v1"},
        "entry_hash": compute_version_hash(
            prev_hash=GENESIS_PREV_HASH,
            asset_id="asset-1",
            version_no=1,
            snapshot={"name": "v1"},
            created_at=_T1,
        ),
        "created_at": _T1,
    }
    second_hash = compute_version_hash(
        prev_hash=first["entry_hash"],
        asset_id="asset-1",
        version_no=2,
        snapshot={"name": "v2"},
        created_at=_T2,
    )
    second = {
        "prev_hash": first["entry_hash"],
        "asset_id": "asset-1",
        "version_no": 2,
        "snapshot": {"name": "v2"},
        "entry_hash": second_hash,
        "created_at": _T2,
    }
    assert verify_version_chain([first, second]) is True
    tampered = dict(second, snapshot={"name": "v2-edited"})
    assert verify_version_chain([first, tampered]) is False
    assert verify_version_chain([]) is True


# -------------------------------------------------------------- assets


async def test_register_asset_writes_genesis_version() -> None:
    service, _, _, versions, _, _ = _service()
    asset = await _register(service)
    assert asset.latest_version_no == 1
    stored = await versions.list_for_asset(asset_id=asset.id, engagement_id=_ENGAGEMENT)
    assert len(stored) == 1
    assert stored[0].prev_hash == GENESIS_PREV_HASH
    assert stored[0].version_no == 1
    assert stored[0].snapshot["name"] == "Bank statements"


async def test_register_asset_rejects_unknown_type_and_role() -> None:
    service, _, _, _, _, _ = _service()
    with pytest.raises(ValidationError):
        await service.register_asset(
            engagement_id=_ENGAGEMENT,
            asset_type="spaceship",
            name="x",
            source_table=None,
            source_id=None,
            owner=None,
            description=None,
            read_roles=[],
            write_roles=[],
            created_by=_USER,
        )
    with pytest.raises(ValidationError):
        await service.register_asset(
            engagement_id=_ENGAGEMENT,
            asset_type="document",
            name="x",
            source_table=None,
            source_id=None,
            owner=None,
            description=None,
            read_roles=["SuperUser"],
            write_roles=[],
            created_by=_USER,
        )


async def test_register_asset_rejects_duplicate_name() -> None:
    service, _, _, _, _, _ = _service()
    await _register(service)
    with pytest.raises(ValidationError):
        await _register(service)


async def test_list_assets_hides_role_restricted_assets() -> None:
    service, _, _, _, _, _ = _service()
    await service.register_asset(
        engagement_id=_ENGAGEMENT,
        asset_type="finding",
        name="Restricted finding",
        source_table=None,
        source_id=None,
        owner=None,
        description=None,
        read_roles=["ComplianceManager"],
        write_roles=["ComplianceManager"],
        created_by=_USER,
    )
    await _register(service)
    assert (
        len(
            await service.list_assets(
                engagement_id=_ENGAGEMENT, role="Auditor", asset_type=None, owner=None, search=None
            )
        )
        == 1
    )
    assert (
        len(
            await service.list_assets(
                engagement_id=_ENGAGEMENT,
                role="ComplianceManager",
                asset_type=None,
                owner=None,
                search=None,
            )
        )
        == 2
    )


async def test_get_unknown_asset_404s() -> None:
    service, _, _, _, _, _ = _service()
    with pytest.raises(NotFoundError):
        await service.get_asset(engagement_id=_ENGAGEMENT, asset_id="missing", role="Auditor")


async def test_update_asset_requires_write_role_and_versions() -> None:
    service, _, _, versions, _, _ = _service()
    asset = await _register(service)
    with pytest.raises(AuthorizationError):
        await service.update_asset(
            engagement_id=_ENGAGEMENT,
            asset_id=asset.id,
            role="CAE",
            owner="new-owner",
            description=None,
            read_roles=None,
            write_roles=None,
            updated_by=_USER,
        )
    updated = await service.update_asset(
        engagement_id=_ENGAGEMENT,
        asset_id=asset.id,
        role="Auditor",
        owner="new-owner",
        description=None,
        read_roles=None,
        write_roles=None,
        updated_by=_USER,
    )
    assert updated.owner == "new-owner"
    assert updated.latest_version_no == 2
    stored = await versions.list_for_asset(asset_id=asset.id, engagement_id=_ENGAGEMENT)
    assert stored[1].supersedes_version_id == stored[0].id
    assert stored[1].snapshot["owner"] == "new-owner"
    assert stored[0].snapshot["owner"] == "owner-1"
    assert (
        await service.verify_versions(engagement_id=_ENGAGEMENT, asset_id=asset.id, role="Auditor")
    )["chain_intact"] is True


async def test_add_version_correction_supersedes_without_mutating() -> None:
    service, _, _, versions, _, _ = _service()
    asset = await _register(service)
    corrected = await service.add_version(
        engagement_id=_ENGAGEMENT,
        asset_id=asset.id,
        role="Auditor",
        snapshot={"name": "Bank statements", "corrected": True},
        note="Fixed the June total.",
        created_by=_USER,
    )
    assert corrected.version_no == 2
    stored = await versions.list_for_asset(asset_id=asset.id, engagement_id=_ENGAGEMENT)
    assert stored[0].snapshot.get("corrected") is None
    assert stored[1].snapshot["corrected"] is True


async def test_verify_detects_tampered_snapshot() -> None:
    service, _, _, versions, _, _ = _service()
    asset = await _register(service)
    stored = await versions.list_for_asset(asset_id=asset.id, engagement_id=_ENGAGEMENT)
    tampered = AssetVersion(
        id=stored[0].id,
        asset_id=stored[0].asset_id,
        engagement_id=stored[0].engagement_id,
        version_no=stored[0].version_no,
        snapshot={"name": "forged"},
        content_hash=stored[0].content_hash,
        prev_hash=stored[0].prev_hash,
        entry_hash=stored[0].entry_hash,
        created_at=stored[0].created_at,
    )
    versions.versions[0] = tampered
    result = await service.verify_versions(
        engagement_id=_ENGAGEMENT, asset_id=asset.id, role="Auditor"
    )
    assert result["chain_intact"] is False


# --------------------------------------------------------- time travel


async def test_time_travel_reconstructs_state_as_of_a_date() -> None:
    service, _, _, _, _, _ = _service(now=_T1)
    asset = await _register(service)
    service._now = _T2  # noqa: SLF001 — the test moves the service clock forward
    await service.update_asset(
        engagement_id=_ENGAGEMENT,
        asset_id=asset.id,
        role="Auditor",
        owner="owner-2",
        description=None,
        read_roles=None,
        write_roles=None,
        updated_by=_USER,
    )
    mid = _T1 + (_T2 - _T1) / 2
    as_of_mid = await service.version_as_of(
        engagement_id=_ENGAGEMENT, asset_id=asset.id, role="Auditor", at=mid
    )
    assert as_of_mid is not None
    assert as_of_mid.version_no == 1
    snapshot = await service.time_travel(engagement_id=_ENGAGEMENT, role="Auditor", at=mid)
    assert snapshot.counts_by_type == {"document": 1}
    assert snapshot.chain_intact is True
    assert snapshot.assets[0]["snapshot"]["owner"] == "owner-1"
    before = await service.version_as_of(
        engagement_id=_ENGAGEMENT,
        asset_id=asset.id,
        role="Auditor",
        at=_T1 - timedelta(days=1),
    )
    assert before is None


async def test_time_travel_rejects_future_date() -> None:
    service, _, _, _, _, _ = _service(now=_T1)
    with pytest.raises(ValidationError):
        await service.time_travel(engagement_id=_ENGAGEMENT, role="Auditor", at=_T2)


# -------------------------------------------------------------- lineage


async def test_lineage_add_and_view() -> None:
    service, _, _, _, _, _ = _service()
    parent = await _register(service, name="Source document")
    child = await _register(service, name="Finding one", asset_type="finding")
    with pytest.raises(ValidationError):
        await service.add_lineage(
            engagement_id=_ENGAGEMENT,
            role="Auditor",
            parent_asset_id=child.id,
            child_asset_id=child.id,
            relation="cited by",
        )
    link = await service.add_lineage(
        engagement_id=_ENGAGEMENT,
        role="Auditor",
        parent_asset_id=parent.id,
        child_asset_id=child.id,
        relation="cited by",
    )
    assert link["relation"] == "cited by"
    view = await service.asset_lineage(engagement_id=_ENGAGEMENT, asset_id=child.id, role="Auditor")
    assert [a.id for a in view.ancestors] == [parent.id]
    parent_view = await service.asset_lineage(
        engagement_id=_ENGAGEMENT, asset_id=parent.id, role="Auditor"
    )
    assert [a.id for a in parent_view.descendants] == [child.id]


# ----------------------------------------------------- promotion gates


def test_llm_promotion_gate_passes_and_fails_closed() -> None:
    passing = evaluate_promotion_gate(
        {
            "citation_precision": 0.9,
            "citation_recall": 0.85,
            "abstention_rate": 0.9,
            "cost_per_task_usd": 0.5,
            "latency_p95_ms": 30000.0,
            "canary_cases": 2,
        }
    )
    assert passing["passed"] is True
    missing = evaluate_promotion_gate({"citation_precision": 0.9})
    assert missing["passed"] is False
    assert missing["checks"]["citation_recall"]["reason"] == "no measurement"
    no_canary = evaluate_promotion_gate(
        {
            "citation_precision": 0.9,
            "citation_recall": 0.9,
            "abstention_rate": 0.9,
            "cost_per_task_usd": 0.5,
            "latency_p95_ms": 1000.0,
            "canary_cases": 0,
        }
    )
    assert no_canary["checks"]["abstention_rate"]["skipped"] is True


def test_ensemble_gate_fails_closed_without_measurements() -> None:
    assert evaluate_ensemble_gate({})["passed"] is False
    assert evaluate_ensemble_gate({"precision": 0.9, "recall": 0.85})["passed"] is True


async def test_unified_registry_shows_gate_and_eval_history() -> None:
    service, _, _, _, _, _ = _service()
    models = await service.list_registry_models(engagement_id=_ENGAGEMENT)
    assert [m.alias for m in models] == ["audit-primary", "fraud-ensemble v3"]
    llm = models[0]
    assert llm.kind == "llm"
    assert llm.gate_passed() is True
    assert llm.eval_run_count == 3
    ensemble = models[1]
    assert ensemble.kind == "ensemble"
    assert ensemble.gate_passed() is False
    prompts = await service.list_registry_prompts()
    assert prompts[0].role == "finding_draft"


async def test_sync_registry_is_idempotent() -> None:
    service, _, assets, _, _, _ = _service()
    first = await service.sync_registry(engagement_id=_ENGAGEMENT, created_by=_USER)
    assert first == {"models": 2, "prompts": 1, "skipped": 0}
    second = await service.sync_registry(engagement_id=_ENGAGEMENT, created_by=_USER)
    assert second == {"models": 0, "prompts": 0, "skipped": 3}
    assert (
        len(
            await assets.list_for_engagement(
                engagement_id=_ENGAGEMENT, asset_type="model", owner=None, search=None
            )
        )
        == 2
    )


# -------------------------------------------------------------- gateway


async def test_gateway_events_and_spend() -> None:
    service, _, _, _, _, _ = _service()
    events = await service.gateway_events(
        engagement_id=_ENGAGEMENT, model_alias=None, user_id=None, limit=10
    )
    assert len(events) == 1
    assert events[0]["cost_usd"] == 0.01
    assert events[0]["fallback_used"] is False
    with pytest.raises(ValidationError):
        await service.gateway_events(
            engagement_id=_ENGAGEMENT, model_alias=None, user_id=None, limit=0
        )
    summary = await service.gateway_spend(engagement_id=_ENGAGEMENT)
    assert summary.total_cost_usd == 0.01
    assert summary.daily_budget_usd is None


# ------------------------------------------------------------------ jobs


async def test_create_job_validates_kind_and_schedule() -> None:
    service, _, _, _, _, _ = _service()
    with pytest.raises(ValidationError):
        await service.create_job(
            engagement_id=_ENGAGEMENT,
            name="x",
            kind="teleport",
            schedule="0 2 * * *",
            created_by=_USER,
        )
    with pytest.raises(ValidationError):
        await service.create_job(
            engagement_id=_ENGAGEMENT,
            name="x",
            kind="eval",
            schedule="daily",
            created_by=_USER,
        )
    job = await service.create_job(
        engagement_id=_ENGAGEMENT,
        name="Nightly Xero sync",
        kind="xero_sync",
        schedule="0 2 * * *",
        created_by=_USER,
    )
    assert job.enabled is True
    disabled = await service.set_job_enabled(
        engagement_id=_ENGAGEMENT, job_id=job.id, enabled=False
    )
    assert disabled.enabled is False
    with pytest.raises(NotFoundError):
        await service.set_job_enabled(engagement_id=_ENGAGEMENT, job_id="missing", enabled=True)


async def test_record_job_run_validates_and_history_merges_sources() -> None:
    service, _, _, _, jobs, job_runs = _service()
    job = await service.create_job(
        engagement_id=_ENGAGEMENT,
        name="Nightly eval",
        kind="eval",
        schedule="0 3 * * *",
        created_by=_USER,
    )
    with pytest.raises(ValidationError):
        await service.record_job_run(
            engagement_id=_ENGAGEMENT,
            job_id=job.id,
            kind="eval",
            status="exploded",
            attempt=1,
            duration_ms=None,
            error=None,
            alert_sent=False,
            created_by=_USER,
        )
    with pytest.raises(ValidationError):
        await service.record_job_run(
            engagement_id=_ENGAGEMENT,
            job_id=job.id,
            kind="xero_sync",
            status="failed",
            attempt=1,
            duration_ms=None,
            error=None,
            alert_sent=False,
            created_by=_USER,
        )
    run = await service.record_job_run(
        engagement_id=_ENGAGEMENT,
        job_id=job.id,
        kind="eval",
        status="failed",
        attempt=2,
        duration_ms=90000,
        error="provider timeout",
        alert_sent=True,
        created_by=_USER,
    )
    assert run.alert_sent is True
    history = await service.job_run_history(engagement_id=_ENGAGEMENT, kind=None, limit=10)
    # Newest first: the Xero run (Dec) sorts ahead of the catalog run (Jun).
    assert [h["source"] for h in history] == ["xero_sync", "catalog"]
    catalog_run = next(h for h in history if h["source"] == "catalog")
    assert catalog_run["kind"] == "eval"
    assert catalog_run["status"] == "failed"
    assert [
        h["kind"]
        for h in await service.job_run_history(
            engagement_id=_ENGAGEMENT, kind="xero_sync", limit=10
        )
    ] == ["xero_sync"]
    assert job_runs.runs[0].attempt == 2
    assert jobs.jobs[job.id].name == "Nightly eval"


# -------------------------------------------------- ask the engagement


def test_ask_routing_is_deterministic() -> None:
    routed = route_question_to_ask_template("how many findings are confirmed?")
    assert routed is not None and routed.key == "findings_by_status"
    assert route_question_to_ask_template("what is the weather?") is None


async def test_ask_returns_sql_rows_verbalisation_and_citations() -> None:
    service, _, assets, _, _, _ = _service()
    answer = await service.ask(
        engagement_id=_ENGAGEMENT,
        question="How many findings are confirmed?",
        run_by=_USER,
    )
    assert answer.routed is True
    assert answer.template_key == "findings_by_status"
    assert "reporting.findings" in (answer.sql or "")
    assert answer.row_count == 2
    assert "3 findings" in answer.verbalisation
    assert answer.verbaliser_alias == "audit-primary"
    assert answer.model_verbalised is False
    assert answer.citations
    assert answer.asset_id is not None
    stored = await assets.get(asset_id=answer.asset_id, engagement_id=_ENGAGEMENT)
    assert stored is not None
    assert stored.asset_type == "ask_answer"


async def test_ask_unrouted_question_says_so() -> None:
    service, _, _, _, _, _ = _service()
    answer = await service.ask(
        engagement_id=_ENGAGEMENT,
        question="What is the weather today?",
        run_by=_USER,
    )
    assert answer.routed is False
    assert answer.sql is None
    assert answer.asset_id is None
