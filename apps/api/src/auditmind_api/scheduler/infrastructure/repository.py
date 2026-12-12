"""Postgres repository for the Scheduler context.

ORM over this context's own ``scheduler`` table only.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.scheduler.domain.entities import (
    SchedulerRun,
    SchedulerRunKind,
    SchedulerRunStatus,
)
from auditmind_api.scheduler.infrastructure.models import SchedulerRunModel


def _uuid(value: str | None) -> uuid.UUID | None:
    return uuid.UUID(value) if value else None


def _uuid_required(value: str) -> uuid.UUID:
    return uuid.UUID(value)


def _run_to_entity(model: SchedulerRunModel) -> SchedulerRun:
    return SchedulerRun(
        id=str(model.id),
        kind=SchedulerRunKind(model.kind),
        engagement_id=str(model.engagement_id) if model.engagement_id else None,
        job_id=str(model.job_id) if model.job_id else None,
        status=SchedulerRunStatus(model.status),
        detail=model.detail,
        error=model.error,
        next_run_at=model.next_run_at,
        started_at=model.started_at,
        finished_at=model.finished_at,
    )


class PostgresSchedulerRepository:
    """SQLAlchemy implementation of :class:`SchedulerRepository`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_run(self, run: SchedulerRun) -> SchedulerRun:
        model = SchedulerRunModel(id=_uuid_required(run.id))
        model.kind = run.kind.value
        model.engagement_id = _uuid(run.engagement_id)
        model.job_id = _uuid(run.job_id)
        model.status = run.status.value
        model.detail = run.detail
        model.error = run.error
        model.next_run_at = run.next_run_at
        model.started_at = run.started_at
        model.finished_at = run.finished_at
        self._session.add(model)
        await self._session.flush()
        return _run_to_entity(model)

    async def update_run(self, run: SchedulerRun) -> SchedulerRun:
        model = await self._session.get(SchedulerRunModel, _uuid_required(run.id))
        if model is None:
            raise ValueError(f"Scheduler run {run.id} not found.")
        model.status = run.status.value
        model.detail = run.detail
        model.error = run.error
        model.next_run_at = run.next_run_at
        model.finished_at = run.finished_at
        await self._session.flush()
        return _run_to_entity(model)

    async def list_runs(self, *, engagement_id: str | None, limit: int) -> list[SchedulerRun]:
        # The history view shows an engagement's runs plus the global
        # retention runs (engagement_id NULL) — retention enforces every
        # engagement in one pass, and its rows carry no engagement data.
        if engagement_id is None:
            query = select(SchedulerRunModel).order_by(SchedulerRunModel.started_at.desc())
        else:
            query = (
                select(SchedulerRunModel)
                .where(
                    (SchedulerRunModel.engagement_id == _uuid_required(engagement_id))
                    | (SchedulerRunModel.engagement_id.is_(None))
                )
                .order_by(SchedulerRunModel.started_at.desc())
            )
        result = await self._session.execute(query.limit(limit))
        return [_run_to_entity(m) for m in result.scalars().all()]

    async def latest_run(
        self, *, kind: SchedulerRunKind, engagement_id: str | None
    ) -> SchedulerRun | None:
        query = select(SchedulerRunModel).where(SchedulerRunModel.kind == kind.value)
        if engagement_id is None:
            query = query.where(SchedulerRunModel.engagement_id.is_(None))
        else:
            query = query.where(SchedulerRunModel.engagement_id == _uuid_required(engagement_id))
        result = await self._session.execute(
            query.order_by(SchedulerRunModel.started_at.desc()).limit(1)
        )
        model = result.scalars().first()
        return _run_to_entity(model) if model is not None else None
