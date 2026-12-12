"""HTTP routes for the dashboards bounded context — configurable risk
dashboards and their shareable read-only views.

The shared-dashboard endpoint (``GET /v1/dashboards/shared/{token}``) is the
one route in this context without authN/authZ: the token *is* the credential.
It returns the dashboard's name, widget list, and computed aggregates only —
never raw transactions, documents, or findings beyond the top-findings titles
the dashboard owner chose to share. Unsharing clears the token, so a revoked
link stops working immediately.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder

from auditmind_api.dashboards.application.services import DashboardService
from auditmind_api.dashboards.domain.entities import (
    DashboardConfig,
    DashboardData,
    DashboardWidget,
)
from auditmind_api.dashboards.interface.dependencies import get_dashboard_service
from auditmind_api.dashboards.interface.schemas import (
    CreateDashboardRequest,
    UpdateDashboardRequest,
)
from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.cache import get_cache, get_or_set
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

GOLD_MARTS_CACHE_TTL_SECONDS = 30

router = APIRouter(tags=["dashboards"])


def _widget_response(widget: DashboardWidget) -> dict[str, object]:
    return {"type": widget.type, "title": widget.title}


def _dashboard_response(dashboard: DashboardConfig) -> dict[str, object]:
    return {
        "id": dashboard.id,
        "engagement_id": dashboard.engagement_id,
        "name": dashboard.name,
        "widgets": [_widget_response(w) for w in dashboard.widgets],
        "is_shared": dashboard.is_shared,
        "share_token": dashboard.share_token,
        "created_by": dashboard.created_by,
        "created_at": dashboard.created_at.isoformat(),
        "updated_at": dashboard.updated_at.isoformat(),
    }


def _data_response(data: DashboardData) -> dict[str, object]:
    return {
        "heatmap": (
            [
                {
                    "anomaly_type": c.anomaly_type,
                    "severity": c.severity,
                    "count": c.count,
                }
                for c in data.heatmap
            ]
            if data.heatmap is not None
            else None
        ),
        "vendor_network_nodes": (
            [
                {
                    "name": n.name,
                    "transaction_count": n.transaction_count,
                    "anomaly_count": n.anomaly_count,
                }
                for n in data.vendor_network_nodes
            ]
            if data.vendor_network_nodes is not None
            else None
        ),
        "vendor_network_edges": (
            [
                {
                    "source": e.source,
                    "target": e.target,
                    "shared_entity_id": e.shared_entity_id,
                }
                for e in data.vendor_network_edges
            ]
            if data.vendor_network_edges is not None
            else None
        ),
        "trends": (
            [
                {
                    "month": p.month,
                    "transaction_count": p.transaction_count,
                    "anomaly_count": p.anomaly_count,
                    "mean_risk_score": p.mean_risk_score,
                }
                for p in data.trends
            ]
            if data.trends is not None
            else None
        ),
        "top_findings": (
            [
                {
                    "id": f.id,
                    "title": f.title,
                    "severity": f.severity,
                    "status": f.status,
                }
                for f in data.top_findings
            ]
            if data.top_findings is not None
            else None
        ),
    }


@router.get("/v1/dashboards/shared/{share_token}")
async def get_shared_dashboard(
    share_token: str,
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    """Read-only view of a shared dashboard, gated by its token alone. No
    session, no membership — the token is the credential, and unsharing
    clears it."""
    dashboard, data = await dashboard_service.get_shared_dashboard_data(share_token=share_token)
    return {"dashboard": _dashboard_response(dashboard), "data": _data_response(data)}


@router.get("/v1/engagements/{engagement_id}/dashboards")
async def list_dashboards(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> list[dict[str, object]]:
    dashboards = await dashboard_service.list_dashboards(membership.engagement_id)
    return [_dashboard_response(d) for d in dashboards]


@router.post("/v1/engagements/{engagement_id}/dashboards", status_code=201)
async def create_dashboard(
    body: CreateDashboardRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    created = await dashboard_service.create_dashboard(
        engagement_id=membership.engagement_id,
        name=body.name,
        widgets=[w.model_dump() for w in body.widgets],
        actor_id=user.id,
    )
    return _dashboard_response(created)


@router.get("/v1/engagements/{engagement_id}/dashboards/{dashboard_id}")
async def get_dashboard(
    dashboard_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    dashboard = await dashboard_service.get_dashboard(dashboard_id, membership.engagement_id)
    return _dashboard_response(dashboard)


@router.patch("/v1/engagements/{engagement_id}/dashboards/{dashboard_id}")
async def update_dashboard(
    dashboard_id: str,
    body: UpdateDashboardRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    updated = await dashboard_service.update_dashboard(
        dashboard_id=dashboard_id,
        engagement_id=membership.engagement_id,
        name=body.name,
        widgets=([w.model_dump() for w in body.widgets] if body.widgets is not None else None),
        actor_id=user.id,
    )
    return _dashboard_response(updated)


@router.delete("/v1/engagements/{engagement_id}/dashboards/{dashboard_id}")
async def delete_dashboard(
    dashboard_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    await dashboard_service.delete_dashboard(
        dashboard_id=dashboard_id,
        engagement_id=membership.engagement_id,
        actor_id=user.id,
    )
    return {"deleted": True, "id": dashboard_id}


@router.get("/v1/engagements/{engagement_id}/analytics/gold-marts")
async def get_gold_marts(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    """Gold-mart analytics: findings by severity, risk by vendor, monthly
    trends, and top findings. Computed from the engagement's real tables and cached
    for ``GOLD_MARTS_CACHE_TTL_SECONDS`` (the ``generated_at`` field shows when). The
    membership check above runs before the cache is read, and the key is per engagement."""
    engagement_id = membership.engagement_id

    async def compute() -> dict[str, object]:
        result = await dashboard_service.get_gold_marts(engagement_id)
        # Round-trip through the same encoder FastAPI uses, so a cache hit and a miss return
        # identical JSON (Decimals and datetimes included).
        encoded: dict[str, object] = jsonable_encoder(result)
        return encoded

    cached: dict[str, object] = await get_or_set(
        get_cache(),
        f"gold-marts:{engagement_id}",
        compute,
        ttl_seconds=GOLD_MARTS_CACHE_TTL_SECONDS,
    )
    return cached


@router.get("/v1/engagements/{engagement_id}/dashboards/{dashboard_id}/data")
async def get_dashboard_data(
    dashboard_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    dashboard, data = await dashboard_service.get_dashboard_data(
        dashboard_id=dashboard_id, engagement_id=membership.engagement_id
    )
    return {"dashboard": _dashboard_response(dashboard), "data": _data_response(data)}


@router.post("/v1/engagements/{engagement_id}/dashboards/{dashboard_id}/share")
async def share_dashboard(
    dashboard_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    shared = await dashboard_service.share_dashboard(
        dashboard_id=dashboard_id,
        engagement_id=membership.engagement_id,
        actor_id=user.id,
    )
    return _dashboard_response(shared)


@router.post("/v1/engagements/{engagement_id}/dashboards/{dashboard_id}/unshare")
async def unshare_dashboard(
    dashboard_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    dashboard_service: DashboardService = Depends(get_dashboard_service),
) -> dict[str, object]:
    unshared = await dashboard_service.unshare_dashboard(
        dashboard_id=dashboard_id,
        engagement_id=membership.engagement_id,
        actor_id=user.id,
    )
    return _dashboard_response(unshared)
