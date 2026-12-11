"""FastAPI dependencies wiring the dashboards context into the request lifecycle."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.dashboards.application.services import DashboardService
from auditmind_api.dashboards.infrastructure.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.dashboards.infrastructure.data_source import PostgresDashboardDataSource
from auditmind_api.dashboards.infrastructure.repository import PostgresDashboardRepository
from auditmind_api.shared.database import get_db_session


def get_dashboard_service(
    session: AsyncSession = Depends(get_db_session),
) -> DashboardService:
    return DashboardService(
        repository=PostgresDashboardRepository(session),
        data_source=PostgresDashboardDataSource(session),
        audit_recorder=PostgresAuditTrailRecorder(session),
    )
