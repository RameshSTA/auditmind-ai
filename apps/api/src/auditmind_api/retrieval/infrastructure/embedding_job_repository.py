"""Postgres-backed implementation of the ``EmbeddingJobRepository`` port."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.retrieval.domain.entities import EmbeddingJob, EmbeddingJobStatus
from auditmind_api.retrieval.infrastructure.models import EmbeddingJobModel


def _to_entity(model: EmbeddingJobModel) -> EmbeddingJob:
    return EmbeddingJob(
        id=str(model.id),
        engagement_id=str(model.engagement_id),
        document_id=str(model.document_id),
        status=EmbeddingJobStatus(model.status),
        embedded_count=model.embedded_count,
        error=model.error,
        created_at=model.created_at,
        finished_at=model.finished_at,
        retry_count=model.retry_count,
        next_attempt_at=model.next_attempt_at,
    )


class PostgresEmbeddingJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, job: EmbeddingJob) -> EmbeddingJob:
        model = EmbeddingJobModel(
            id=uuid.UUID(job.id),
            engagement_id=uuid.UUID(job.engagement_id),
            document_id=uuid.UUID(job.document_id),
            status=job.status.value,
            embedded_count=job.embedded_count,
            error=job.error,
            retry_count=job.retry_count,
            next_attempt_at=job.next_attempt_at,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_entity(model)

    async def update(self, job: EmbeddingJob) -> EmbeddingJob:
        result = await self._session.execute(
            select(EmbeddingJobModel).where(EmbeddingJobModel.id == job.id)
        )
        model = result.scalar_one()
        model.status = job.status.value
        model.embedded_count = job.embedded_count
        model.error = job.error
        model.finished_at = job.finished_at
        model.retry_count = job.retry_count
        model.next_attempt_at = job.next_attempt_at
        await self._session.flush()
        await self._session.refresh(model)
        return _to_entity(model)

    async def get(self, job_id: str) -> EmbeddingJob | None:
        result = await self._session.execute(
            select(EmbeddingJobModel).where(EmbeddingJobModel.id == job_id)
        )
        model = result.scalars().first()
        return _to_entity(model) if model else None

    async def list_for_document(self, document_id: str) -> list[EmbeddingJob]:
        result = await self._session.execute(
            select(EmbeddingJobModel)
            .where(EmbeddingJobModel.document_id == document_id)
            .order_by(EmbeddingJobModel.created_at.desc(), EmbeddingJobModel.id.desc())
        )
        return [_to_entity(m) for m in result.scalars().all()]

    async def list_for_engagement(self, engagement_id: str) -> list[EmbeddingJob]:
        result = await self._session.execute(
            select(EmbeddingJobModel)
            .where(EmbeddingJobModel.engagement_id == engagement_id)
            .order_by(EmbeddingJobModel.created_at.desc(), EmbeddingJobModel.id.desc())
        )
        return [_to_entity(m) for m in result.scalars().all()]
