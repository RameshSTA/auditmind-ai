"""FastAPI dependencies wiring the Catalog context into the request lifecycle."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.catalog.application.governed_service import GovernedCatalogService
from auditmind_api.catalog.application.services import CatalogService
from auditmind_api.catalog.infrastructure.governed_repository import (
    GovernedCatalogSource,
    PostgresAssetRepository,
    PostgresAssetVersionRepository,
    PostgresJobRunRepository,
    PostgresScheduledJobRepository,
)
from auditmind_api.catalog.infrastructure.repository import (
    PostgresCatalogSource,
    PostgresDatasetMetadataRepository,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session


def get_catalog_service(
    session: AsyncSession = Depends(get_db_session),
) -> CatalogService:
    return CatalogService(
        source=PostgresCatalogSource(session),
        metadata_repository=PostgresDatasetMetadataRepository(session),
    )


def get_audit_recorder(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresAuditTrailRecorder:
    return PostgresAuditTrailRecorder(session)


def get_governed_catalog_service(
    session: AsyncSession = Depends(get_db_session),
) -> GovernedCatalogService:
    return GovernedCatalogService(
        source=GovernedCatalogSource(session),
        assets=PostgresAssetRepository(session),
        versions=PostgresAssetVersionRepository(session),
        jobs=PostgresScheduledJobRepository(session),
        job_runs=PostgresJobRunRepository(session),
    )
