"""Domain entities for the dashboards bounded context.

A dashboard is a saved, configurable view of an engagement's risk data: a
name plus an ordered list of widgets. Widgets are data, not code — a widget
is a type plus a title, and the data endpoint computes each widget's numbers
live from the engagement's real tables, so a dashboard never goes stale and
never stores a copy of the numbers it shows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

#: The four widget types a dashboard can hold. A widget type is the whole
#: contract: the data endpoint knows how to compute each one, the UI knows
#: how to render each one, and anything else is rejected at save time.
WidgetType = Literal["heatmap", "vendor_network", "trends", "top_findings"]

WIDGET_TYPES: tuple[str, ...] = ("heatmap", "vendor_network", "trends", "top_findings")

MAX_WIDGETS = 8


@dataclass(frozen=True)
class DashboardWidget:
    type: WidgetType
    title: str


@dataclass(frozen=True)
class DashboardConfig:
    id: str
    engagement_id: str
    name: str
    widgets: list[DashboardWidget]
    is_shared: bool
    share_token: str | None
    created_by: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class HeatmapCell:
    anomaly_type: str
    severity: str
    count: int


@dataclass(frozen=True)
class VendorNode:
    name: str
    transaction_count: int
    anomaly_count: int


@dataclass(frozen=True)
class VendorEdge:
    source: str
    target: str
    shared_entity_id: str


@dataclass(frozen=True)
class TrendPoint:
    month: str
    transaction_count: int
    anomaly_count: int
    mean_risk_score: float | None


@dataclass(frozen=True)
class TopFinding:
    id: str
    title: str
    severity: str
    status: str


@dataclass(frozen=True)
class DashboardData:
    """The computed numbers for one dashboard's widgets. A widget the
    dashboard does not include is ``None`` here, not an empty list — the
    endpoint only computes what the dashboard asks for, and the UI only
    renders what it got."""

    heatmap: list[HeatmapCell] | None
    vendor_network_nodes: list[VendorNode] | None
    vendor_network_edges: list[VendorEdge] | None
    trends: list[TrendPoint] | None
    top_findings: list[TopFinding] | None
