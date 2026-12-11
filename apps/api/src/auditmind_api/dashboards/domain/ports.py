"""Repository ports for the dashboards bounded context."""

from __future__ import annotations

from typing import Any, Protocol

from auditmind_api.dashboards.domain.entities import DashboardConfig, DashboardWidget


class DashboardRepository(Protocol):
    async def list_for_engagement(self, engagement_id: str) -> list[DashboardConfig]: ...

    async def get(self, dashboard_id: str) -> DashboardConfig | None: ...

    async def get_by_share_token(self, share_token: str) -> DashboardConfig | None: ...

    async def create(
        self,
        *,
        engagement_id: str,
        name: str,
        widgets: list[DashboardWidget],
        created_by: str,
    ) -> DashboardConfig: ...

    async def update(
        self,
        dashboard_id: str,
        *,
        name: str | None,
        widgets: list[DashboardWidget] | None,
    ) -> DashboardConfig | None: ...

    async def set_share(
        self, dashboard_id: str, *, shared: bool, share_token: str | None
    ) -> DashboardConfig | None: ...

    async def soft_delete(self, dashboard_id: str) -> None: ...


class DashboardDataSource(Protocol):
    """Live aggregates over an engagement's real tables, one method per widget
    type. No widget data is ever stored — a dashboard re-opened later shows
    current numbers, and a shared dashboard shows what the data says now."""

    async def heatmap(self, engagement_id: str) -> list[dict[str, Any]]: ...

    async def vendor_network(
        self, engagement_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]: ...

    async def trends(self, engagement_id: str) -> list[dict[str, Any]]: ...

    async def top_findings(
        self, engagement_id: str, *, limit: int = 10
    ) -> list[dict[str, Any]]: ...

    async def gold_marts(self, engagement_id: str) -> dict[str, list[dict[str, Any]]]:
        """The gold-mart aggregates (findings by severity, risk by vendor) —
        the same aggregates the ETL gold stages materialise, computed live
        over the source tables so analytics never waits for a pipeline run."""


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail`` — its own minimal
    protocol, same reasoning as every other context's: the bounded-context
    boundary applies between contexts, not just between layers."""

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, Any] | None,
        after_state: dict[str, Any] | None,
    ) -> None: ...
