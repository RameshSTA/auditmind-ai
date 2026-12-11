"""FastAPI dependencies wiring the Query context into the request lifecycle."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.query.application.services import NotebookService, QueryService
from auditmind_api.query.infrastructure.executor import PostgresQueryExecutor
from auditmind_api.query.infrastructure.hybrid_search import PostgresHybridSearch
from auditmind_api.query.infrastructure.repository import (
    PostgresCellRepository,
    PostgresCellRunRepository,
    PostgresNotebookRepository,
    PostgresQueryRunRepository,
    PostgresSavedQueryRepository,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session


def get_query_service(
    session: AsyncSession = Depends(get_db_session),
) -> QueryService:
    return QueryService(
        executor=PostgresQueryExecutor(session),
        saved_query_repository=PostgresSavedQueryRepository(session),
        query_run_repository=PostgresQueryRunRepository(session),
    )


def get_notebook_service(
    session: AsyncSession = Depends(get_db_session),
    query_service: QueryService = Depends(get_query_service),
) -> NotebookService:
    return NotebookService(
        notebook_repository=PostgresNotebookRepository(session),
        cell_repository=PostgresCellRepository(session),
        cell_run_repository=PostgresCellRunRepository(session),
        query_service=query_service,
        hybrid_search=PostgresHybridSearch(session),
    )


def get_audit_recorder(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresAuditTrailRecorder:
    return PostgresAuditTrailRecorder(session)
