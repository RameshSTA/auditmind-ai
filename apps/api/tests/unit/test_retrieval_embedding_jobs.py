"""Unit tests for async embedding jobs — ``RetrievalService.start_embedding_job`` /
``run_embedding_job`` / ``get_embedding_job`` against in-memory fakes."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from auditmind_api.retrieval.application.exceptions import EmbeddingJobStoreMissingError
from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import (
    ChunkText,
    EmbeddingJob,
    EmbeddingJobStatus,
    SearchResult,
)
from auditmind_api.shared.errors import NotFoundError

_CREATED_AT = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)


class FakeEmbeddingJobRepository:
    """In-memory stand-in for ``PostgresEmbeddingJobRepository`` — records every status
    the service writes, so the lifecycle is observable without a database."""

    def __init__(self) -> None:
        self.jobs: dict[str, EmbeddingJob] = {}
        self.status_history: list[EmbeddingJobStatus] = []

    async def create(self, job: EmbeddingJob) -> EmbeddingJob:
        stored = EmbeddingJob(
            id=job.id,
            engagement_id=job.engagement_id,
            document_id=job.document_id,
            status=job.status,
            embedded_count=job.embedded_count,
            error=job.error,
            created_at=_CREATED_AT,
            finished_at=job.finished_at,
        )
        self.jobs[job.id] = stored
        self.status_history.append(stored.status)
        return stored

    async def update(self, job: EmbeddingJob) -> EmbeddingJob:
        stored = self.jobs[job.id]
        updated = EmbeddingJob(
            id=stored.id,
            engagement_id=stored.engagement_id,
            document_id=stored.document_id,
            status=job.status,
            embedded_count=job.embedded_count,
            error=job.error,
            created_at=stored.created_at,
            finished_at=job.finished_at,
        )
        self.jobs[job.id] = updated
        self.status_history.append(updated.status)
        return updated

    async def get(self, job_id: str) -> EmbeddingJob | None:
        return self.jobs.get(job_id)

    async def list_for_document(self, document_id: str) -> list[EmbeddingJob]:
        return [j for j in self.jobs.values() if j.document_id == document_id]


class FakeChunkSearchIndex:
    async def search(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        return []


class FakeChunkTextSource:
    def __init__(self, chunks: list[ChunkText] | None = None) -> None:
        self.chunks = chunks or []

    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]:
        return self.chunks


class FakeEmbeddingGenerator:
    model_id = "fake-embedder-v1"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(t))] for t in texts]


class FailingEmbeddingGenerator(FakeEmbeddingGenerator):
    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("model exploded")


class FakeChunkVectorIndex:
    """Upsert is idempotent like the real ON CONFLICT DO NOTHING one: only chunk ids
    never seen before count as inserted."""

    def __init__(self) -> None:
        self.seen: set[str] = set()
        self.upsert_calls = 0

    async def upsert_embeddings(
        self,
        *,
        engagement_id: str,
        model_id: str,
        embeddings: list[tuple[str, list[float]]],
    ) -> int:
        self.upsert_calls += 1
        new = [chunk_id for chunk_id, _ in embeddings if chunk_id not in self.seen]
        self.seen.update(new)
        return len(new)

    async def search(
        self,
        *,
        engagement_id: str,
        model_id: str,
        query_embedding: list[float],
        limit: int = 20,
    ) -> list[SearchResult]:
        return []


def _make_service(
    *,
    chunks: list[ChunkText] | None = None,
    generator: FakeEmbeddingGenerator | None = None,
    job_repository: FakeEmbeddingJobRepository | None = None,
    with_job_repository: bool = True,
) -> tuple[RetrievalService, FakeEmbeddingJobRepository, FakeChunkVectorIndex]:
    repository = job_repository or FakeEmbeddingJobRepository()
    vector_index = FakeChunkVectorIndex()
    service = RetrievalService(
        chunk_search_index=FakeChunkSearchIndex(),
        chunk_text_source=FakeChunkTextSource(chunks=chunks),
        embedding_generator=generator or FakeEmbeddingGenerator(),
        chunk_vector_index=vector_index,
        embedding_job_repository=repository if with_job_repository else None,
    )
    return service, repository, vector_index


_CHUNKS = [ChunkText(chunk_id="c1", text="hello"), ChunkText(chunk_id="c2", text="world!")]


async def test_start_embedding_job_creates_a_pending_job() -> None:
    service, repository, _ = _make_service()

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")

    assert job.status is EmbeddingJobStatus.PENDING
    assert job.engagement_id == "eng-1"
    assert job.document_id == "doc-1"
    assert job.embedded_count == 0
    assert job.error is None
    assert job.created_at == _CREATED_AT
    assert repository.jobs[job.id] == job


async def test_run_embedding_job_pending_to_running_to_succeeded_with_counts() -> None:
    service, repository, vector_index = _make_service(chunks=_CHUNKS)

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")
    finished = await service.run_embedding_job(
        job_id=job.id, engagement_id="eng-1", document_id="doc-1"
    )

    assert finished.status is EmbeddingJobStatus.SUCCEEDED
    assert finished.embedded_count == 2
    assert finished.error is None
    assert finished.finished_at is not None
    assert repository.status_history == [
        EmbeddingJobStatus.PENDING,
        EmbeddingJobStatus.RUNNING,
        EmbeddingJobStatus.SUCCEEDED,
    ]
    assert vector_index.upsert_calls == 1


async def test_run_embedding_job_generator_failure_marks_job_failed() -> None:
    service, repository, _ = _make_service(chunks=_CHUNKS, generator=FailingEmbeddingGenerator())

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")

    with pytest.raises(RuntimeError, match="model exploded"):
        await service.run_embedding_job(
            job_id=job.id, engagement_id="eng-1", document_id="doc-1"
        )

    stored = repository.jobs[job.id]
    assert stored.status is EmbeddingJobStatus.FAILED
    assert stored.error is not None and "model exploded" in stored.error
    assert stored.embedded_count == 0
    assert stored.finished_at is not None


async def test_run_embedding_job_is_idempotent_second_run_embeds_zero() -> None:
    service, repository, _ = _make_service(chunks=_CHUNKS)

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")
    first = await service.run_embedding_job(
        job_id=job.id, engagement_id="eng-1", document_id="doc-1"
    )
    second = await service.run_embedding_job(
        job_id=job.id, engagement_id="eng-1", document_id="doc-1"
    )

    assert first.embedded_count == 2
    assert first.status is EmbeddingJobStatus.SUCCEEDED
    assert second.embedded_count == 0
    assert second.status is EmbeddingJobStatus.SUCCEEDED
    assert repository.jobs[job.id].embedded_count == 0


async def test_run_embedding_job_with_no_chunks_succeeds_with_zero() -> None:
    service, _, _ = _make_service(chunks=[])

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")
    finished = await service.run_embedding_job(
        job_id=job.id, engagement_id="eng-1", document_id="doc-1"
    )

    assert finished.status is EmbeddingJobStatus.SUCCEEDED
    assert finished.embedded_count == 0


async def test_embedding_job_methods_without_a_job_store_raise_clearly() -> None:
    service, _, _ = _make_service(with_job_repository=False)

    with pytest.raises(EmbeddingJobStoreMissingError, match="EmbeddingJobRepository"):
        await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")
    with pytest.raises(EmbeddingJobStoreMissingError, match="EmbeddingJobRepository"):
        await service.run_embedding_job(
            job_id="job-1", engagement_id="eng-1", document_id="doc-1"
        )
    with pytest.raises(EmbeddingJobStoreMissingError, match="EmbeddingJobRepository"):
        await service.get_embedding_job(job_id="job-1", engagement_id="eng-1")


async def test_run_embedding_job_unknown_job_is_not_found() -> None:
    service, _, _ = _make_service()

    with pytest.raises(NotFoundError):
        await service.run_embedding_job(
            job_id="no-such-job", engagement_id="eng-1", document_id="doc-1"
        )


async def test_run_embedding_job_for_another_engagement_is_not_found() -> None:
    service, _, _ = _make_service(chunks=_CHUNKS)

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")

    with pytest.raises(NotFoundError):
        await service.run_embedding_job(
            job_id=job.id, engagement_id="eng-2", document_id="doc-1"
        )


async def test_get_embedding_job_scoped_to_its_engagement() -> None:
    service, _, _ = _make_service()

    job = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")

    assert await service.get_embedding_job(job_id=job.id, engagement_id="eng-1") == job
    assert await service.get_embedding_job(job_id=job.id, engagement_id="eng-2") is None
    assert await service.get_embedding_job(job_id="no-such-job", engagement_id="eng-1") is None


async def test_list_for_document_returns_only_that_documents_jobs() -> None:
    service, repository, _ = _make_service()

    job_a = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")
    await service.start_embedding_job(engagement_id="eng-1", document_id="doc-2")

    listed = await repository.list_for_document("doc-1")

    assert [j.id for j in listed] == [job_a.id]


async def test_list_embedding_jobs_returns_only_this_engagements_jobs() -> None:
    service, _, _ = _make_service()

    job_a = await service.start_embedding_job(engagement_id="eng-1", document_id="doc-1")
    await service.start_embedding_job(engagement_id="eng-2", document_id="doc-1")

    listed = await service.list_embedding_jobs(engagement_id="eng-1", document_id="doc-1")

    assert [j.id for j in listed] == [job_a.id]
    assert await service.list_embedding_jobs(engagement_id="eng-2", document_id="doc-1") != []
    assert await service.list_embedding_jobs(engagement_id="eng-3", document_id="doc-1") == []
