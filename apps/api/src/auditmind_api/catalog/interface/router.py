"""HTTP routes for the catalog bounded context — datasets, lineage, curation.

Reads are live views over the real tables (documents / transactions / findings);
the only write is dataset curation (owner / description / tags), which is audit-logged.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from auditmind_api.catalog.application.services import CatalogService
from auditmind_api.catalog.domain.entities import Dataset, DatasetDetail, LineageGraph
from auditmind_api.catalog.interface.dependencies import (
    get_audit_recorder,
    get_catalog_service,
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


def _dataset_response(dataset: Dataset) -> dict[str, object]:
    return {
        "key": dataset.key,
        "name": dataset.name,
        "kind": dataset.kind,
        "row_count": dataset.row_count,
        "owner": dataset.owner,
        "description": dataset.description,
        "tags": dataset.tags,
    }


def _detail_response(detail: DatasetDetail) -> dict[str, object]:
    return {
        **_dataset_response(detail.dataset),
        "columns": [
            {"name": c.name, "type": c.type, "description": c.description} for c in detail.columns
        ],
        "sample_rows": detail.sample_rows,
        "status_breakdown": detail.status_breakdown,
    }


def _lineage_response(graph: LineageGraph) -> dict[str, object]:
    return {
        "nodes": [
            {"id": n.id, "type": n.type, "label": n.label, "count": n.count} for n in graph.nodes
        ],
        "edges": [
            {"source": e.source, "target": e.target, "label": e.label, "count": e.count}
            for e in graph.edges
        ],
    }


@router.get("/v1/engagements/{engagement_id}/catalog/datasets")
async def list_datasets(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    catalog_service: CatalogService = Depends(get_catalog_service),
) -> list[dict[str, object]]:
    """Every dataset in the engagement with its live row count and curation."""
    datasets = await catalog_service.list_datasets(membership.engagement_id)
    return [_dataset_response(d) for d in datasets]


@router.get("/v1/engagements/{engagement_id}/catalog/datasets/{dataset_key}")
async def get_dataset(
    dataset_key: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    catalog_service: CatalogService = Depends(get_catalog_service),
) -> dict[str, object]:
    """Schema, a real sample of rows, and the status breakdown for one dataset."""
    detail = await catalog_service.get_dataset(
        engagement_id=membership.engagement_id, dataset_key=dataset_key
    )
    return _detail_response(detail)


@router.patch("/v1/engagements/{engagement_id}/catalog/datasets/{dataset_key}")
async def update_dataset_metadata(
    dataset_key: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    catalog_service: CatalogService = Depends(get_catalog_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Curate one dataset: owner, description, tags. Fields omitted from the body keep
    their current value. The change is written to the append-only audit trail, because
    who re-labelled a dataset is itself audit-relevant."""
    owner = body.get("owner")
    description = body.get("description")
    tags = body.get("tags")
    if owner is not None and not isinstance(owner, str):
        raise ValidationError("owner must be a string.")
    if description is not None and not isinstance(description, str):
        raise ValidationError("description must be a string.")
    if tags is not None and not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        raise ValidationError("tags must be a list of strings.")
    dataset = await catalog_service.update_metadata(
        engagement_id=membership.engagement_id,
        dataset_key=dataset_key,
        owner=owner if isinstance(owner, str) else None,
        description=description if isinstance(description, str) else None,
        tags=list(tags) if isinstance(tags, list) else None,
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="catalog.dataset_metadata_updated",
        subject_type="dataset",
        subject_id=dataset_key,
        before_state=None,
        after_state={
            "owner": dataset.owner,
            "description": dataset.description,
            "tags": dataset.tags,
        },
    )
    return _dataset_response(dataset)


@router.get("/v1/engagements/{engagement_id}/catalog/lineage")
async def get_lineage(
    node_type: str | None = None,
    node_id: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    catalog_service: CatalogService = Depends(get_catalog_service),
) -> dict[str, object]:
    """Lineage graph for the engagement — document → chunk → finding, transaction →
    anomaly — computed from the real edges. ``node_type``/``node_id`` narrow it to one
    document's or transaction's subgraph."""
    graph = await catalog_service.lineage(
        engagement_id=membership.engagement_id, node_type=node_type, node_id=node_id
    )
    return _lineage_response(graph)
