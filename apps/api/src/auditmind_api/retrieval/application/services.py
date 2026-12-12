"""Application service for the Retrieval context, covering both the keyword leg and the
vector-embedding leg. No SQL, no HTTP, no model-loading — only coordination of ports, the same
pattern every prior context's service established."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from auditmind_api.retrieval.application.exceptions import EmbeddingJobStoreMissingError
from auditmind_api.retrieval.application.hybrid import DEFAULT_RRF_K, fuse_search_results
from auditmind_api.retrieval.application.query_types import classify_query_type
from auditmind_api.retrieval.application.reranker import (
    LOCAL_RERANKER_LABEL,
    LocalReranker,
    RerankerUnavailableError,
    rerank_fused_shortlist,
)
from auditmind_api.retrieval.domain.entities import (
    ChunkDetail,
    EmbeddingJob,
    EmbeddingJobStatus,
    RetrievalTrace,
    RetrievalTraceLegEntry,
    SearchResult,
)
from auditmind_api.retrieval.domain.ports import (
    ChunkSearchIndex,
    ChunkTextSource,
    ChunkVectorIndex,
    EmbeddingGenerator,
    EmbeddingJobRepository,
    Reranker,
    RetrievalTraceRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError


class RetrievalService:
    def __init__(
        self,
        chunk_search_index: ChunkSearchIndex,
        chunk_text_source: ChunkTextSource,
        embedding_generator: EmbeddingGenerator,
        chunk_vector_index: ChunkVectorIndex,
        embedding_job_repository: EmbeddingJobRepository | None = None,
        reranker: Reranker | None = None,
        trace_repository: RetrievalTraceRepository | None = None,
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
        # The reranker is optional for the same reason: constructions that predate
        # reranking (and tests that only exercise the legs) get the deterministic
        # local reranker; the request-scoped dependency injects the real
        # cross-encoder. A cross-encoder failure degrades to the local reranker
        # inside search_hybrid — never a 500 for a model-load problem.
        self._reranker: Reranker = reranker or LocalReranker()
        self._trace_repository = trace_repository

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
        self,
        *,
        engagement_id: str,
        query: str,
        limit: int = 20,
        k: int = DEFAULT_RRF_K,
        rerank: bool = True,
        created_by: str | None = None,
    ) -> list[SearchResult]:
        """The fused hybrid search — runs the keyword leg and the semantic leg, then combines
        them with reciprocal rank fusion (see ``application/hybrid.py``). Each leg is asked for
        ``limit`` results so the fusion pool is up to ``2 * limit`` before the fused top
        ``limit`` is returned. Both legs empty returns an empty list, not an error.

        With ``rerank`` (the default) the fused shortlist is re-ordered by the injected
        reranker (cross-encoder in production, deterministic local-lexical fallback when
        the model is unavailable — the ``reranker`` label on each result says which one
        actually scored it). The whole search — legs, fusion scores, rerank scores — is
        persisted as a retrieval trace when a trace repository is configured, so a
        reviewer can re-perform the search from the trace alone. A trace-write failure
        never fails the search itself: the results are returned and the failure is
        swallowed here (the trace is audit evidence, not the answer).
        """
        keyword_results = await self.search_chunks(
            engagement_id=engagement_id, query=query, limit=limit
        )
        semantic_results = await self.search_semantic(
            engagement_id=engagement_id, query=query, limit=limit
        )
        fused = fuse_search_results(keyword_results, semantic_results, k=k, limit=limit * 2)
        reranker_label: str | None = None
        if rerank and fused:
            try:
                results = rerank_fused_shortlist(
                    query=query, fused=fused, reranker=self._reranker, limit=limit
                )
                reranker_label = self._reranker.label
            except RerankerUnavailableError:
                results = rerank_fused_shortlist(
                    query=query, fused=fused, reranker=LocalReranker(), limit=limit
                )
                reranker_label = LOCAL_RERANKER_LABEL
        else:
            results = fused[:limit]
        if self._trace_repository is not None:
            await self._record_trace(
                engagement_id=engagement_id,
                query=query,
                limit=limit,
                keyword_results=keyword_results,
                semantic_results=semantic_results,
                fused=fused,
                results=results,
                reranker_label=reranker_label,
                created_by=created_by,
            )
        return results

    async def _record_trace(
        self,
        *,
        engagement_id: str,
        query: str,
        limit: int,
        keyword_results: list[SearchResult],
        semantic_results: list[SearchResult],
        fused: list[SearchResult],
        results: list[SearchResult],
        reranker_label: str | None,
        created_by: str | None,
    ) -> None:
        """Persists one retrieval trace; best-effort (see ``search_hybrid``)."""
        try:
            trace = RetrievalTrace(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                query=query,
                query_type=classify_query_type(query),
                filters={"engagement_id": engagement_id},
                top_k=limit,
                keyword_leg=tuple(
                    RetrievalTraceLegEntry(
                        chunk_id=r.chunk_id,
                        document_id=r.document_id,
                        rank=i + 1,
                        score=r.rank,
                    )
                    for i, r in enumerate(keyword_results)
                ),
                semantic_leg=tuple(
                    RetrievalTraceLegEntry(
                        chunk_id=r.chunk_id,
                        document_id=r.document_id,
                        rank=i + 1,
                        score=r.rank,
                    )
                    for i, r in enumerate(semantic_results)
                ),
                fused=tuple((r.chunk_id, r.fused_score or 0.0) for r in fused),
                reranked=tuple((r.chunk_id, r.rerank_score) for r in results),
                reranker=reranker_label,
                created_by=created_by,
            )
            assert self._trace_repository is not None
            await self._trace_repository.create(trace)
        except Exception:  # noqa: BLE001 — a trace-write failure must never fail the search
            return

    async def get_retrieval_trace(
        self, *, trace_id: str, engagement_id: str
    ) -> RetrievalTrace | None:
        """One trace, only when it belongs to this engagement (a trace id from
        another engagement looks like a miss, never a leak)."""
        if self._trace_repository is None:
            return None
        trace = await self._trace_repository.get(trace_id)
        if trace is None or trace.engagement_id != engagement_id:
            return None
        return trace

    async def list_retrieval_traces(
        self, *, engagement_id: str, limit: int = 50
    ) -> list[RetrievalTrace]:
        if self._trace_repository is None:
            return []
        return await self._trace_repository.list_for_engagement(engagement_id, limit=limit)

    async def get_chunk_detail(self, *, chunk_id: str, engagement_id: str) -> ChunkDetail | None:
        """One chunk with its audit-unit provenance — the citation click's
        target. A chunk from another engagement looks like a miss, never a leak."""
        detail = await self._chunk_text_source.get_chunk_detail(chunk_id=chunk_id)
        if detail is None or detail.engagement_id != engagement_id:
            return None
        return detail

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

    async def list_embedding_jobs_for_engagement(self, *, engagement_id: str) -> list[EmbeddingJob]:
        """The engagement-wide embedding queue — every job for every document, newest
        first. The per-document list answers for a document a user is already looking
        at; this answers "what is stuck in the queue" for the whole engagement."""
        repository = self._require_job_repository()
        return await repository.list_for_engagement(engagement_id)

    async def retry_embedding_job(self, *, job_id: str, engagement_id: str) -> EmbeddingJob:
        """Retries a failed embedding job: back to ``pending`` with the retry count
        bumped and the next attempt scheduled with exponential backoff — 2^retries
        minutes, capped at 60 — so a transient embedding failure does not retry
        instantly in a tight loop, and the queue stays inspectable. Only a ``failed``
        job can be retried; anything else is a 400, and a job from another engagement
        is a 404. Note the backoff is a *recorded* schedule for any future automatic
        scheduler: a manual retry is a human explicitly overriding it, so the router
        runs the job in the background immediately rather than sleeping until
        ``next_attempt_at``."""
        repository = self._require_job_repository()
        job = await repository.get(job_id)
        if job is None or job.engagement_id != engagement_id:
            raise NotFoundError(f"Embedding job {job_id} not found.")
        if job.status != EmbeddingJobStatus.FAILED:
            raise ValidationError(
                f"Only a failed embedding job can be retried; job {job_id} is "
                f"{job.status.value}."
            )
        retry_count = job.retry_count + 1
        backoff_minutes = min(2**retry_count, 60)
        return await repository.update(
            replace(
                job,
                status=EmbeddingJobStatus.PENDING,
                error=None,
                finished_at=None,
                retry_count=retry_count,
                next_attempt_at=datetime.now(UTC) + timedelta(minutes=backoff_minutes),
            )
        )

    async def get_embedding_job(self, *, job_id: str, engagement_id: str) -> EmbeddingJob | None:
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
