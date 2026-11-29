"""Application service for the Retrieval context, covering both the keyword leg and the
vector-embedding leg. No SQL, no HTTP, no model-loading — only coordination of ports, the same
pattern every prior context's service established."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime

from auditmind_api.retrieval.application.exceptions import EmbeddingJobStoreMissingError
from auditmind_api.retrieval.application.hybrid import DEFAULT_RRF_K, fuse_search_results
from auditmind_api.retrieval.domain.entities import (
    EmbeddingJob,
    EmbeddingJobStatus,
    SearchResult,
)
from auditmind_api.retrieval.domain.ports import (
    ChunkSearchIndex,
    ChunkTextSource,
    ChunkVectorIndex,
    EmbeddingGenerator,
    EmbeddingJobRepository,
)
from auditmind_api.shared.errors import NotFoundError


class RetrievalService:
    def __init__(
        self,
        chunk_search_index: ChunkSearchIndex,
        chunk_text_source: ChunkTextSource,
        embedding_generator: EmbeddingGenerator,
        chunk_vector_index: ChunkVectorIndex,
        embedding_job_repository: EmbeddingJobRepository | None = None,
    ) -> None:
        self._index = chunk_search_index
        self._chunk_text_source = chunk_text_source
        self._embedding_generator = embedding_generator
        self._vector_index = chunk_vector_index
        # Optional for backward compatibility with existing constructions (unit tests and any
        # other caller that only uses the search / synchronous-embed paths). The async job
        # methods refuse to run without it rather than silently falling back to synchronous
        # embedding — see _require_job_repository().
        self._job_repository = embedding_job_repository

    async def search_chunks(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        return await self._index.search(engagement_id=engagement_id, query=query, limit=limit)

    async def embed_document(self, *, engagement_id: str, document_id: str) -> int:
        """Generates and stores embeddings for every chunk of a document.

        Synchronous with the request rather than an asynchronous batch job — there is no job
        queue yet to run it on. A document with no chunks (e.g. still ``received``, not yet
        parsed) embeds zero rows rather than erroring; the caller can re-trigger once ingestion
        completes.
        """
        chunks = await self._chunk_text_source.list_chunk_texts(document_id=document_id)
        if not chunks:
            return 0
        vectors = await self._embedding_generator.embed([c.text for c in chunks])
        pairs = [(chunk.chunk_id, vector) for chunk, vector in zip(chunks, vectors, strict=True)]
        return await self._vector_index.upsert_embeddings(
            engagement_id=engagement_id,
            model_id=self._embedding_generator.model_id,
            embeddings=pairs,
        )

    async def search_semantic(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]:
        """The vector-embedding leg's search — embeds the query with the same model every stored
        chunk embedding used, then ranks by cosine similarity."""
        [query_embedding] = await self._embedding_generator.embed([query])
        return await self._vector_index.search(
            engagement_id=engagement_id,
            model_id=self._embedding_generator.model_id,
            query_embedding=query_embedding,
            limit=limit,
        )

    async def search_hybrid(
        self, *, engagement_id: str, query: str, limit: int = 20, k: int = DEFAULT_RRF_K
    ) -> list[SearchResult]:
        """The fused hybrid search — runs the keyword leg and the semantic leg, then combines
        them with reciprocal rank fusion (see ``application/hybrid.py``). Each leg is asked for
        ``limit`` results so the fusion pool is up to ``2 * limit`` before the fused top
        ``limit`` is returned. Both legs empty returns an empty list, not an error."""
        keyword_results = await self.search_chunks(
            engagement_id=engagement_id, query=query, limit=limit
        )
        semantic_results = await self.search_semantic(
            engagement_id=engagement_id, query=query, limit=limit
        )
        return fuse_search_results(keyword_results, semantic_results, k=k, limit=limit)

    def _require_job_repository(self) -> EmbeddingJobRepository:
        if self._job_repository is None:
            raise EmbeddingJobStoreMissingError(
                "RetrievalService was constructed without an EmbeddingJobRepository, "
                "so asynchronous embedding jobs are unavailable."
            )
        return self._job_repository

    async def start_embedding_job(self, *, engagement_id: str, document_id: str) -> EmbeddingJob:
        """Creates a ``pending`` embedding job and returns it. The embedding itself does not
        run here — the caller runs :meth:`run_embedding_job` afterwards (the router does so as
        a FastAPI background task, after the 202 response)."""
        repository = self._require_job_repository()
        job = EmbeddingJob(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            document_id=document_id,
            status=EmbeddingJobStatus.PENDING,
        )
        return await repository.create(job)

    async def run_embedding_job(
        self, *, job_id: str, engagement_id: str, document_id: str
    ) -> EmbeddingJob:
        """Runs one embedding job to completion, recording its progress on the job record:
        ``pending`` → ``running`` → ``succeeded`` (with the inserted-row count) or ``failed``
        (with the error message). A failure is recorded on the job *and* re-raised, so the
        background-task runner still sees (and logs) it. Idempotent: re-running a succeeded
        job re-embeds through the same ON CONFLICT DO NOTHING upsert, inserts 0 new rows, and
        still succeeds."""
        repository = self._require_job_repository()
        job = await repository.get(job_id)
        if job is None or job.engagement_id != engagement_id or job.document_id != document_id:
            raise NotFoundError(f"Embedding job {job_id} not found.")
        job = await repository.update(replace(job, status=EmbeddingJobStatus.RUNNING))
        try:
            embedded_count = await self.embed_document(
                engagement_id=engagement_id, document_id=document_id
            )
        except Exception as exc:
            await repository.update(
                replace(
                    job,
                    status=EmbeddingJobStatus.FAILED,
                    error=str(exc),
                    finished_at=datetime.now(UTC),
                )
            )
            raise RuntimeError(f"Embedding job {job_id} failed: {exc}") from exc
        return await repository.update(
            replace(
                job,
                status=EmbeddingJobStatus.SUCCEEDED,
                embedded_count=embedded_count,
                finished_at=datetime.now(UTC),
            )
        )

    async def get_embedding_job(
        self, *, job_id: str, engagement_id: str
    ) -> EmbeddingJob | None:
        """Returns the job only when it belongs to this engagement — a job id from another
        engagement looks like a miss (``None`` → 404 at the router), never a leak."""
        repository = self._require_job_repository()
        job = await repository.get(job_id)
        if job is None or job.engagement_id != engagement_id:
            return None
        return job

    async def list_embedding_jobs(
        self, *, engagement_id: str, document_id: str
    ) -> list[EmbeddingJob]:
        """Every embedding job ever started for one document, newest first — the history a
        user needs after navigating away from the page that started the job (the single-job
        GET only answers for a job id they still hold). Filtered to this engagement, so a
        document id from another engagement returns an empty list, never its jobs."""
        repository = self._require_job_repository()
        jobs = await repository.list_for_document(document_id=document_id)
        mine = [job for job in jobs if job.engagement_id == engagement_id]
        return sorted(
            mine, key=lambda job: job.created_at or datetime.min.replace(tzinfo=UTC), reverse=True
        )
