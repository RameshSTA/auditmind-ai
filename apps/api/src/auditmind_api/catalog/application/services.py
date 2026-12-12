"""Catalog application service — coordinates the read source and the metadata store.

No SQL, no HTTP here: only coordination of the ports, the same pattern
``identity.application.services.IdentityService`` established.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from auditmind_api.catalog.domain.entities import (
    DATASET_KEYS,
    Dataset,
    DatasetDetail,
    DatasetMetadata,
    LineageGraph,
)
from auditmind_api.catalog.domain.ports import (
    CatalogSource,
    DatasetMetadataRepository,
)
from auditmind_api.shared.errors import NotFoundError

# Display names — the only place the catalog's human-readable dataset names live.
_DATASET_NAMES: dict[str, tuple[str, str]] = {
    "documents": ("Evidence documents", "uploaded evidence files"),
    "transactions": ("Transactions", "imported financial transactions"),
    "findings": ("Findings", "auditor findings"),
}


class CatalogService:
    def __init__(
        self,
        source: CatalogSource,
        metadata_repository: DatasetMetadataRepository,
    ) -> None:
        self._source = source
        self._metadata = metadata_repository

    def _require_dataset(self, dataset_key: str) -> None:
        if dataset_key not in DATASET_KEYS:
            raise NotFoundError(f"Dataset {dataset_key} not found.")

    async def list_datasets(self, engagement_id: str) -> list[Dataset]:
        """Every dataset with its live row count and curation, in catalog order."""
        metadata = {
            m.dataset_key: m for m in await self._metadata.list_for_engagement(engagement_id)
        }
        datasets: list[Dataset] = []
        for key in DATASET_KEYS:
            name, kind = _DATASET_NAMES[key]
            meta = metadata.get(key)
            datasets.append(
                Dataset(
                    key=key,
                    name=name,
                    kind=kind,
                    row_count=await self._source.dataset_row_count(
                        engagement_id=engagement_id, dataset_key=key
                    ),
                    owner=meta.owner if meta else None,
                    description=meta.description if meta else None,
                    tags=list(meta.tags) if meta else [],
                )
            )
        return datasets

    async def get_dataset(self, *, engagement_id: str, dataset_key: str) -> DatasetDetail:
        """Schema, real sample rows and status breakdown for one dataset. An unknown
        key 404s — the catalog never invents a dataset."""
        self._require_dataset(dataset_key)
        name, kind = _DATASET_NAMES[dataset_key]
        meta = await self._metadata.get(engagement_id=engagement_id, dataset_key=dataset_key)
        columns = await self._source.get_columns(
            engagement_id=engagement_id, dataset_key=dataset_key
        )
        return DatasetDetail(
            dataset=Dataset(
                key=dataset_key,
                name=name,
                kind=kind,
                row_count=await self._source.dataset_row_count(
                    engagement_id=engagement_id, dataset_key=dataset_key
                ),
                owner=meta.owner if meta else None,
                description=meta.description if meta else None,
                tags=list(meta.tags) if meta else [],
            ),
            columns=columns or [],
            sample_rows=await self._source.sample_rows(
                engagement_id=engagement_id, dataset_key=dataset_key, limit=5
            ),
            status_breakdown=await self._source.status_breakdown(
                engagement_id=engagement_id, dataset_key=dataset_key
            ),
        )

    async def update_metadata(
        self,
        *,
        engagement_id: str,
        dataset_key: str,
        owner: str | None,
        description: str | None,
        tags: list[str] | None,
    ) -> Dataset:
        """Upserts the curation for one dataset. ``None`` fields keep their current
        value; ``tags`` replaces the whole list when given. Returns the dataset as the
        list view sees it, so the caller never has to re-fetch."""
        self._require_dataset(dataset_key)
        existing = await self._metadata.get(engagement_id=engagement_id, dataset_key=dataset_key)
        metadata = DatasetMetadata(
            id=existing.id if existing else str(uuid.uuid4()),
            engagement_id=engagement_id,
            dataset_key=dataset_key,
            owner=owner if owner is not None else (existing.owner if existing else None),
            description=(
                description
                if description is not None
                else (existing.description if existing else None)
            ),
            tags=list(tags) if tags is not None else (list(existing.tags) if existing else []),
            updated_at=datetime.now(UTC),
        )
        saved = await self._metadata.upsert(metadata)
        name, kind = _DATASET_NAMES[dataset_key]
        return Dataset(
            key=dataset_key,
            name=name,
            kind=kind,
            row_count=await self._source.dataset_row_count(
                engagement_id=engagement_id, dataset_key=dataset_key
            ),
            owner=saved.owner,
            description=saved.description,
            tags=list(saved.tags),
        )

    async def lineage(
        self, *, engagement_id: str, node_type: str | None, node_id: str | None
    ) -> LineageGraph:
        """Engagement lineage graph, optionally narrowed to one node's subgraph."""
        if node_type is not None and node_type not in ("document", "transaction"):
            raise NotFoundError(f"Lineage node type {node_type} not supported.")
        return await self._source.lineage(
            engagement_id=engagement_id, node_type=node_type, node_id=node_id
        )
