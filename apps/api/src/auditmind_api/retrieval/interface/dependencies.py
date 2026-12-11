"""FastAPI dependencies wiring the Retrieval context into the request lifecycle."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from functools import lru_cache
from typing import Any

import structlog
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.ports import EmbeddingGenerator
from auditmind_api.retrieval.infrastructure.bge_m3_embedding_generator import (
    BgeM3EmbeddingGenerator,
)
from auditmind_api.retrieval.infrastructure.chunk_text_source import PostgresChunkTextSource
from auditmind_api.retrieval.infrastructure.cross_encoder_reranker import (
    CrossEncoderReranker,
)
from auditmind_api.retrieval.infrastructure.embedding_index import PgVectorChunkIndex
from auditmind_api.retrieval.infrastructure.embedding_job_repository import (
    PostgresEmbeddingJobRepository,
)
from auditmind_api.retrieval.infrastructure.search_index import PostgresFullTextSearchIndex
from auditmind_api.retrieval.infrastructure.trace_repository import (
    PostgresRetrievalTraceRepository,
)
from auditmind_api.shared.database import get_db_session, get_session_factory, set_rls_user_context

logger = structlog.get_logger(__name__)


def build_retrieval_service(
    session: AsyncSession, embedding_generator: EmbeddingGenerator
) -> RetrievalService:
    """Builds a :class:`RetrievalService` bound to one session — the single construction site
    for both the request-scoped dependency below and the background embedding-job runner,
    so the two can never drift apart (same indexes, same job repository)."""
    return RetrievalService(
        chunk_search_index=PostgresFullTextSearchIndex(session),
        chunk_text_source=PostgresChunkTextSource(session),
        embedding_generator=embedding_generator,
        chunk_vector_index=PgVectorChunkIndex(session),
        embedding_job_repository=PostgresEmbeddingJobRepository(session),
        # The real cross-encoder (loaded lazily on first rerank); a load
        # failure degrades to the deterministic local reranker inside the
        # service — see the adapter's docstring.
        reranker=CrossEncoderReranker(),
        trace_repository=PostgresRetrievalTraceRepository(session),
    )


@lru_cache(maxsize=1)
def get_embedding_generator() -> EmbeddingGenerator:
    """Process-wide singleton, not one per request — the underlying model load
    (``bge_m3_embedding_generator._load_model``) is itself cached, but constructing a new
    ``BgeM3EmbeddingGenerator`` per request costs nothing extra either way; cached here so a test
    can override this exact callable with ``app.dependency_overrides`` to swap in a fake without
    ever importing (let alone loading) the real model."""
    return BgeM3EmbeddingGenerator()


def get_retrieval_service(
    session: AsyncSession = Depends(get_db_session),
    embedding_generator: EmbeddingGenerator = Depends(get_embedding_generator),
) -> RetrievalService:
    return build_retrieval_service(session, embedding_generator)


async def run_embedding_job_in_background(
    *,
    job_id: str,
    engagement_id: str,
    document_id: str,
    user_id: str,
) -> None:
    """Runs one async embedding job to completion on a *fresh* session of its own.

    This is the fix for the original background-task wiring, which handed FastAPI's
    ``BackgroundTasks`` the request-scoped service — whose session belongs to the request
    that already answered (``get_db_session`` commits and closes it once the 202 response
    is sent). A background task running on that closed session fails before it can mark
    the job ``running``, so the job sat in ``pending`` forever with no error recorded —
    the exact failure a real user hits the first time they embed a document
    asynchronously. This runner instead opens a new session from the process-wide
    factory, re-binds the same RLS user context (the job's rows are engagement-scoped,
    so the background write is still access-checked by the database), and commits the
    outcome itself — success or the ``failed`` status ``run_embedding_job`` recorded
    before re-raising. A failure is logged and swallowed here: the job row already
    carries the error for the user to poll, and re-raising from a background task would
    only add a server traceback for a failure that is already recorded.
    """
    factory = get_session_factory()
    async with factory() as session:
        await set_rls_user_context(session, user_id=user_id)
        service = build_retrieval_service(session, get_embedding_generator())
        try:
            await service.run_embedding_job(
                job_id=job_id, engagement_id=engagement_id, document_id=document_id
            )
        except Exception as exc:
            # Persist the FAILED status recorded on the job row before giving up; without
            # this commit the failure would be rolled back with the session and the job
            # would look merely "pending" forever.
            await session.commit()
            logger.warning(
                "embedding_job_failed",
                job_id=job_id,
                engagement_id=engagement_id,
                document_id=document_id,
                error=str(exc),
            )
            return
        await session.commit()


EMBEDDING_QUEUE = "embedding"


async def enqueue_embedding_job(
    *, job_id: str, engagement_id: str, document_id: str, user_id: str
) -> None:
    """Queue-backed replacement for the in-process runner: records a durable job that
    ``scripts/run_worker.py`` picks up. ``dedupe_key`` is the embedding job id, so a repeated
    enqueue (a retry click) never queues the same job twice while it is still open."""
    from auditmind_api.shared.jobs import get_job_queue

    await get_job_queue().enqueue(
        EMBEDDING_QUEUE,
        {
            "job_id": job_id,
            "engagement_id": engagement_id,
            "document_id": document_id,
            "user_id": user_id,
        },
        max_attempts=3,
        dedupe_key=job_id,
    )


async def handle_embedding_queue_job(job: Any) -> None:
    """Worker-side handler. The embedding job row carries its own failed status and error, so
    the runner swallows failures; a payload without the needed ids is permanent."""
    from auditmind_api.shared.jobs import PermanentJobError

    try:
        kwargs = {
            key: str(job.payload[key])
            for key in ("job_id", "engagement_id", "document_id", "user_id")
        }
    except KeyError as exc:
        raise PermanentJobError(f"missing payload field {exc}") from exc
    await run_embedding_job_in_background(**kwargs)


def get_embedding_job_background_runner() -> Callable[..., Coroutine[Any, Any, None]]:
    """Returns the background-task callable for embedding jobs as a dependency, so tests can
    override this one callable with a fake (driving their fake service) without ever
    touching the real session factory — the same override seam every other service in
    this codebase gets via ``app.dependency_overrides``."""
    from auditmind_api.shared.settings import get_settings

    if get_settings().job_backend == "queue":
        return enqueue_embedding_job
    return run_embedding_job_in_background
