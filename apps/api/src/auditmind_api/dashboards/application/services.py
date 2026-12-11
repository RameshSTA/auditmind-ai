"""Application service for configurable dashboards.

A dashboard is a saved list of widgets; the numbers are always computed live
by the data source, never stored. Sharing is a token, not an account: anyone
with the link sees the dashboard's aggregates (and nothing else — the public
endpoint returns the same ``DashboardData`` shape, never raw rows).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from auditmind_api.dashboards.domain.entities import (
    MAX_WIDGETS,
    WIDGET_TYPES,
    DashboardConfig,
    DashboardData,
    DashboardWidget,
    HeatmapCell,
    TopFinding,
    TrendPoint,
    VendorEdge,
    VendorNode,
)
from auditmind_api.dashboards.domain.ports import (
    AuditTrailRecorder,
    DashboardDataSource,
    DashboardRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError


def validate_widgets(widgets: list[dict[str, object]]) -> list[DashboardWidget]:
    """Validates a raw widget list from a request body. Every widget needs a
    known type and a non-empty title; at most ``MAX_WIDGETS`` widgets; the
    same type may appear at most once (a second heatmap would show the same
    numbers twice, which is a configuration mistake, not a feature)."""
    if not widgets:
        raise ValidationError("A dashboard needs at least one widget.")
    if len(widgets) > MAX_WIDGETS:
        raise ValidationError(f"A dashboard holds at most {MAX_WIDGETS} widgets.")
    seen: set[str] = set()
    validated: list[DashboardWidget] = []
    for widget in widgets:
        widget_type = widget.get("type")
        title = widget.get("title")
        if widget_type not in WIDGET_TYPES:
            raise ValidationError(
                f"Unknown widget type {widget_type!r}. " f"Known types: {', '.join(WIDGET_TYPES)}."
            )
        if not isinstance(title, str) or not title.strip():
            raise ValidationError("Every widget needs a non-empty title.")
        if widget_type in seen:
            raise ValidationError(f"Widget type {widget_type!r} appears more than once.")
        seen.add(str(widget_type))
        validated.append(DashboardWidget(type=widget_type, title=title.strip()))  # type: ignore[arg-type]
    return validated


class DashboardService:
    def __init__(
        self,
        repository: DashboardRepository,
        data_source: DashboardDataSource,
        audit_recorder: AuditTrailRecorder,
    ) -> None:
        self._repository = repository
        self._data_source = data_source
        self._audit = audit_recorder

    async def list_dashboards(self, engagement_id: str) -> list[DashboardConfig]:
        return await self._repository.list_for_engagement(engagement_id)

    async def get_dashboard(self, dashboard_id: str, engagement_id: str) -> DashboardConfig:
        dashboard = await self._repository.get(dashboard_id)
        if dashboard is None or dashboard.engagement_id != engagement_id:
            raise NotFoundError(f"Dashboard {dashboard_id!r} not found.")
        return dashboard

    async def create_dashboard(
        self,
        *,
        engagement_id: str,
        name: str,
        widgets: list[dict[str, object]],
        actor_id: str,
    ) -> DashboardConfig:
        name = name.strip()
        if not name:
            raise ValidationError("A dashboard needs a non-empty name.")
        validated = validate_widgets(widgets)
        created = await self._repository.create(
            engagement_id=engagement_id, name=name, widgets=validated, created_by=actor_id
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="dashboards.dashboard_created",
            subject_type="dashboard",
            subject_id=created.id,
            before_state=None,
            after_state={"name": name, "widgets": [w.type for w in validated]},
        )
        return created

    async def update_dashboard(
        self,
        *,
        dashboard_id: str,
        engagement_id: str,
        name: str | None,
        widgets: list[dict[str, object]] | None,
        actor_id: str,
    ) -> DashboardConfig:
        dashboard = await self.get_dashboard(dashboard_id, engagement_id)
        validated = validate_widgets(widgets) if widgets is not None else None
        clean_name = name.strip() if name is not None else None
        if clean_name is not None and not clean_name:
            raise ValidationError("A dashboard needs a non-empty name.")
        updated = await self._repository.update(dashboard_id, name=clean_name, widgets=validated)
        assert updated is not None
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="dashboards.dashboard_updated",
            subject_type="dashboard",
            subject_id=dashboard.id,
            before_state={"name": dashboard.name},
            after_state={"name": updated.name},
        )
        return updated

    async def delete_dashboard(
        self, *, dashboard_id: str, engagement_id: str, actor_id: str
    ) -> None:
        dashboard = await self.get_dashboard(dashboard_id, engagement_id)
        await self._repository.soft_delete(dashboard_id)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="dashboards.dashboard_deleted",
            subject_type="dashboard",
            subject_id=dashboard.id,
            before_state={"name": dashboard.name},
            after_state=None,
        )

    async def share_dashboard(
        self, *, dashboard_id: str, engagement_id: str, actor_id: str
    ) -> DashboardConfig:
        dashboard = await self.get_dashboard(dashboard_id, engagement_id)
        token = dashboard.share_token or str(uuid.uuid4())
        shared = await self._repository.set_share(dashboard_id, shared=True, share_token=token)
        assert shared is not None
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="dashboards.dashboard_shared",
            subject_type="dashboard",
            subject_id=dashboard.id,
            before_state={"is_shared": dashboard.is_shared},
            after_state={"is_shared": True},
        )
        return shared

    async def unshare_dashboard(
        self, *, dashboard_id: str, engagement_id: str, actor_id: str
    ) -> DashboardConfig:
        dashboard = await self.get_dashboard(dashboard_id, engagement_id)
        # Unsharing clears the token, so an old link stops working the moment
        # the dashboard is unshared — revoking is not "hide the link".
        unshared = await self._repository.set_share(dashboard_id, shared=False, share_token=None)
        assert unshared is not None
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="dashboards.dashboard_unshared",
            subject_type="dashboard",
            subject_id=dashboard.id,
            before_state={"is_shared": dashboard.is_shared},
            after_state={"is_shared": False},
        )
        return unshared

    async def get_dashboard_data(
        self, *, dashboard_id: str, engagement_id: str
    ) -> tuple[DashboardConfig, DashboardData]:
        dashboard = await self.get_dashboard(dashboard_id, engagement_id)
        return dashboard, await self._compute_data(dashboard)

    async def get_gold_marts(self, engagement_id: str) -> dict[str, Any]:
        """Analytics payload fed by the gold marts: the two mart aggregates
        plus the trends and top-findings widgets, all computed live from the
        engagement's real tables. Nothing here is stored."""
        marts = await self._data_source.gold_marts(engagement_id)
        trends = await self._data_source.trends(engagement_id)
        top_findings = await self._data_source.top_findings(engagement_id)
        return {
            "engagement_id": engagement_id,
            "generated_at": datetime.now(UTC).isoformat(),
            "findings_by_severity": marts["findings_by_severity"],
            "risk_by_vendor": marts["risk_by_vendor"],
            "trends": trends,
            "top_findings": top_findings,
        }

    async def get_shared_dashboard_data(
        self, *, share_token: str
    ) -> tuple[DashboardConfig, DashboardData]:
        dashboard = await self._repository.get_by_share_token(share_token)
        if dashboard is None:
            raise NotFoundError("Shared dashboard not found.")
        return dashboard, await self._compute_data(dashboard)

    async def _compute_data(self, dashboard: DashboardConfig) -> DashboardData:
        types = {w.type for w in dashboard.widgets}
        heatmap = vendor_nodes = vendor_edges = trends = top_findings = None
        if "heatmap" in types:
            rows = await self._data_source.heatmap(dashboard.engagement_id)
            heatmap = [
                HeatmapCell(
                    anomaly_type=str(r["anomaly_type"]),
                    severity=str(r["severity"]),
                    count=int(r["count"]),
                )
                for r in rows
            ]
        if "vendor_network" in types:
            node_rows, edge_rows = await self._data_source.vendor_network(dashboard.engagement_id)
            vendor_nodes = [
                VendorNode(
                    name=str(r["name"]),
                    transaction_count=int(r["transaction_count"]),
                    anomaly_count=int(r["anomaly_count"]),
                )
                for r in node_rows
            ]
            vendor_edges = [
                VendorEdge(
                    source=str(r["source"]),
                    target=str(r["target"]),
                    shared_entity_id=str(r["shared_entity_id"]),
                )
                for r in edge_rows
            ]
        if "trends" in types:
            rows = await self._data_source.trends(dashboard.engagement_id)
            trends = [
                TrendPoint(
                    month=str(r["month"]),
                    transaction_count=int(r["transaction_count"]),
                    anomaly_count=int(r["anomaly_count"]),
                    mean_risk_score=(
                        float(r["mean_risk_score"]) if r["mean_risk_score"] is not None else None
                    ),
                )
                for r in rows
            ]
        if "top_findings" in types:
            rows = await self._data_source.top_findings(dashboard.engagement_id)
            top_findings = [
                TopFinding(
                    id=str(r["id"]),
                    title=str(r["title"]),
                    severity=str(r["severity"]),
                    status=str(r["status"]),
                )
                for r in rows
            ]
        return DashboardData(
            heatmap=heatmap,
            vendor_network_nodes=vendor_nodes,
            vendor_network_edges=vendor_edges,
            trends=trends,
            top_findings=top_findings,
        )
