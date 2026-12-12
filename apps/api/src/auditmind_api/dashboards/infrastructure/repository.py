"""Postgres repository for dashboard configs (``dashboards.dashboard_configs``)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.dashboards.domain.entities import (
    WIDGET_TYPES,
    DashboardConfig,
    DashboardWidget,
    WidgetType,
)
from auditmind_api.dashboards.infrastructure.models import DashboardConfigModel


def _to_entity(model: DashboardConfigModel) -> DashboardConfig:
    # Widgets were validated at write time; a stored widget with an unknown
    # type is corrupt data, not a rendering decision — fail loudly here
    # rather than rendering a widget the data endpoint cannot compute.
    widgets: list[DashboardWidget] = []
    for w in model.widgets or []:
        widget_type = str(w["type"])
        if widget_type not in WIDGET_TYPES:
            raise ValueError(f"Stored dashboard widget has unknown type {widget_type!r}.")
        widgets.append(DashboardWidget(type=cast(WidgetType, widget_type), title=str(w["title"])))
    return DashboardConfig(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        name=model.name,
        widgets=widgets,
        is_shared=model.is_shared,
        share_token=str(model.share_token) if model.share_token is not None else None,
        created_by=str(model.created_by) if model.created_by is not None else None,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


class PostgresDashboardRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_engagement(self, engagement_id: str) -> list[DashboardConfig]:
        result = await self._session.execute(
            select(DashboardConfigModel)
            .where(
                DashboardConfigModel.engagement_id == uuid.UUID(engagement_id),
                DashboardConfigModel.deleted_at.is_(None),
            )
            .order_by(DashboardConfigModel.created_at.desc(), DashboardConfigModel.id.desc())
        )
        return [_to_entity(m) for m in result.scalars().all()]

    async def get(self, dashboard_id: str) -> DashboardConfig | None:
        result = await self._session.execute(
            select(DashboardConfigModel).where(
                DashboardConfigModel.id == uuid.UUID(dashboard_id),
                DashboardConfigModel.deleted_at.is_(None),
            )
        )
        model = result.scalars().one_or_none()
        return _to_entity(model) if model is not None else None

    async def get_by_share_token(self, share_token: str) -> DashboardConfig | None:
        # A shared dashboard is readable by token alone, so this method must
        # also enforce what the token grants: only dashboards that are
        # currently shared and not deleted. An unshared token returns None
        # here, never the config.
        result = await self._session.execute(
            select(DashboardConfigModel).where(
                DashboardConfigModel.share_token == uuid.UUID(share_token),
                DashboardConfigModel.is_shared.is_(True),
                DashboardConfigModel.deleted_at.is_(None),
            )
        )
        model = result.scalars().one_or_none()
        return _to_entity(model) if model is not None else None

    async def create(
        self,
        *,
        engagement_id: str,
        name: str,
        widgets: list[DashboardWidget],
        created_by: str,
    ) -> DashboardConfig:
        model = DashboardConfigModel(
            engagement_id=uuid.UUID(engagement_id),
            name=name,
            widgets=[{"type": w.type, "title": w.title} for w in widgets],
            created_by=uuid.UUID(created_by),
        )
        self._session.add(model)
        await self._session.flush()
        return _to_entity(model)

    async def update(
        self,
        dashboard_id: str,
        *,
        name: str | None,
        widgets: list[DashboardWidget] | None,
    ) -> DashboardConfig | None:
        result = await self._session.execute(
            select(DashboardConfigModel).where(
                DashboardConfigModel.id == uuid.UUID(dashboard_id),
                DashboardConfigModel.deleted_at.is_(None),
            )
        )
        model = result.scalars().one_or_none()
        if model is None:
            return None
        if name is not None:
            model.name = name
        if widgets is not None:
            model.widgets = [{"type": w.type, "title": w.title} for w in widgets]
        model.updated_at = datetime.now(UTC)
        await self._session.flush()
        return _to_entity(model)

    async def set_share(
        self, dashboard_id: str, *, shared: bool, share_token: str | None
    ) -> DashboardConfig | None:
        result = await self._session.execute(
            select(DashboardConfigModel).where(
                DashboardConfigModel.id == uuid.UUID(dashboard_id),
                DashboardConfigModel.deleted_at.is_(None),
            )
        )
        model = result.scalars().one_or_none()
        if model is None:
            return None
        model.is_shared = shared
        model.share_token = uuid.UUID(share_token) if share_token is not None else None
        model.updated_at = datetime.now(UTC)
        await self._session.flush()
        return _to_entity(model)

    async def soft_delete(self, dashboard_id: str) -> None:
        result = await self._session.execute(
            select(DashboardConfigModel).where(
                DashboardConfigModel.id == uuid.UUID(dashboard_id),
                DashboardConfigModel.deleted_at.is_(None),
            )
        )
        model = result.scalars().one_or_none()
        if model is not None:
            model.deleted_at = datetime.now(UTC)
            await self._session.flush()
