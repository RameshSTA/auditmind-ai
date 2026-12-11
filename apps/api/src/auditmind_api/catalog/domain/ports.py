"""Catalog ports — the boundary the application service talks to.

``CatalogSource`` is a read-only view over tables owned by other bounded contexts
(ingestion / risk / reporting / retrieval). Per the import-linter convention, a context
that needs another context's data defines its own minimal port instead of importing
that context's internals — the catalog's source is exactly that port, implemented in
``infrastructure`` with raw SQL reads.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from auditmind_api.catalog.domain.entities import (
    DatasetColumn,
    DatasetMetadata,
    LineageGraph,
)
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


class CatalogSource(Protocol):
    """Live reads over the real dataset tables."""

    async def dataset_row_count(self, *, engagement_id: str, dataset_key: str) -> int: ...

    async def get_columns(
        self, *, engagement_id: str, dataset_key: str
    ) -> list[DatasetColumn] | None: ...

    async def sample_rows(
        self, *, engagement_id: str, dataset_key: str, limit: int
    ) -> list[dict[str, object]]: ...

    async def status_breakdown(self, *, engagement_id: str, dataset_key: str) -> dict[str, int]: ...

    async def lineage(
        self, *, engagement_id: str, node_type: str | None, node_id: str | None
    ) -> LineageGraph: ...


class GovernedCatalogSource(Protocol):
    """Wave 6 read port: the unified registry (agent + risk registries),
    gateway usage, Wave 2 job-run history, and deterministic ask SQL.
    Kept separate from ``CatalogSource`` so the Phase 2 dataset source —
    and its test fakes — stay untouched. Implemented in ``infrastructure``
    with raw SQL reads, the same cross-context pattern."""

    async def list_llm_models(self) -> list[RegistryModelEntry]: ...

    async def list_ensemble_models(self) -> list[RegistryModelEntry]: ...

    async def list_prompts(self) -> list[RegistryPromptEntry]: ...

    async def count_eval_runs_for_alias(self, *, engagement_id: str, model_alias: str) -> int: ...

    async def latest_eval_scores_for_alias(
        self, *, engagement_id: str, model_alias: str
    ) -> dict[str, object] | None: ...

    # -- Wave 6: gateway (LiteLLM) reads ---------------------------------

    async def gateway_events(
        self,
        *,
        engagement_id: str,
        model_alias: str | None,
        user_id: str | None,
        limit: int,
    ) -> list[GatewayEvent]: ...

    async def gateway_spend_summary(
        self, *, engagement_id: str, window_hours: int
    ) -> GatewaySpendSummary: ...

    # -- Wave 6: scheduled-job run history (Wave 2 machinery) -----------

    async def xero_sync_runs(
        self, *, engagement_id: str, limit: int
    ) -> list[dict[str, object]]: ...

    async def monitoring_runs(
        self, *, engagement_id: str, limit: int
    ) -> list[dict[str, object]]: ...

    # -- Wave 6: "Ask the engagement" (deterministic SQL) ---------------

    async def run_ask_template(
        self, *, engagement_id: str, sql: str, params: dict[str, object]
    ) -> tuple[list[str], list[dict[str, object]]]: ...


class DatasetMetadataRepository(Protocol):
    """Persistence for the catalog's own curation table."""

    async def get(self, *, engagement_id: str, dataset_key: str) -> DatasetMetadata | None: ...

    async def list_for_engagement(self, engagement_id: str) -> list[DatasetMetadata]: ...

    async def upsert(self, metadata: DatasetMetadata) -> DatasetMetadata: ...


class AssetRepository(Protocol):
    """Persistence for ``catalog.assets`` — the governed asset registry."""

    async def get(self, *, asset_id: str, engagement_id: str) -> CatalogAsset | None: ...

    async def get_by_source(
        self, *, engagement_id: str, source_table: str, source_id: str
    ) -> CatalogAsset | None: ...

    async def list_for_engagement(
        self,
        *,
        engagement_id: str,
        asset_type: str | None,
        owner: str | None,
        search: str | None,
    ) -> list[CatalogAsset]: ...

    async def create(self, asset: CatalogAsset) -> CatalogAsset: ...

    async def update(self, asset: CatalogAsset) -> CatalogAsset: ...

    async def add_lineage(
        self,
        *,
        engagement_id: str,
        parent_asset_id: str,
        child_asset_id: str,
        relation: str,
    ) -> AssetLineageLink: ...

    async def lineage_for_asset(
        self, *, engagement_id: str, asset_id: str
    ) -> tuple[list[CatalogAsset], list[CatalogAsset], list[AssetLineageLink]]: ...


class AssetVersionRepository(Protocol):
    """Persistence for ``catalog.asset_versions`` — the immutable versioned
    evidence store. Versions are only ever inserted, never updated."""

    async def latest_for_asset(self, *, asset_id: str) -> AssetVersion | None: ...

    async def list_for_asset(self, *, asset_id: str, engagement_id: str) -> list[AssetVersion]: ...

    async def as_of(self, *, asset_id: str, at: datetime) -> AssetVersion | None: ...

    async def list_as_of(self, *, engagement_id: str, at: datetime) -> list[AssetVersion]: ...

    async def create(self, version: AssetVersion) -> AssetVersion: ...


class ScheduledJobRepository(Protocol):
    """Persistence for ``catalog.scheduled_jobs``."""

    async def get(self, *, job_id: str, engagement_id: str) -> ScheduledJob | None: ...

    async def list_for_engagement(
        self, *, engagement_id: str, kind: str | None
    ) -> list[ScheduledJob]: ...

    async def create(self, job: ScheduledJob) -> ScheduledJob: ...

    async def update(self, job: ScheduledJob) -> ScheduledJob: ...


class JobRunRepository(Protocol):
    """Persistence for ``catalog.job_runs`` — append-only run history."""

    async def list_for_engagement(
        self, *, engagement_id: str, kind: str | None, limit: int
    ) -> list[JobRun]: ...

    async def create(self, run: JobRun) -> JobRun: ...
