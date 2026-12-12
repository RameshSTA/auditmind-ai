"""Adapter ports for the Retrieval context.

``ChunkSearchIndex`` and ``ChunkTextSource`` are the two things this context needs from
``ingestion``: a way to run a keyword search over its chunks, and a way to read a document's
chunks' raw text to embed them. Each is this context's own minimal protocol, not a shared import —
the same ``ChunkLookup``/``AuditTrailRecorder`` convention already established: each bounded
context defines the shape of what it needs from another context, never the other context's own
port or ORM model.

``EmbeddingGenerator`` and ``ChunkVectorIndex`` are this context's own concerns — the first talks
to a local BGE-M3 model, the second talks to a table this context owns
(``retrieval.chunk_embeddings``). Both are ports (not called directly) for the same reason
``ChunkSearchIndex`` is: the application layer stays testable against fakes, and the real model /
real pgvector-backed adapter is a swap, not a redesign, if either changes.
"""

from __future__ import annotations

from typing import Protocol

from auditmind_api.retrieval.domain.entities import (
    ChunkDetail,
    ChunkText,
    EmbeddingJob,
    RerankedResult,
    RetrievalTrace,
    SearchResult,
)


class Reranker(Protocol):
    """Re-orders a fused shortlist against the query text. ``label`` names the
    implementation honestly (``cross-encoder/...`` vs ``local-lexical``) and is
    recorded on every result it scores — the swap-in point for a different
    cross-encoder is exactly this port: implement it, inject it, nothing above
    changes."""

    label: str

    def rerank(self, *, query: str, candidates: list[SearchResult]) -> list[RerankedResult]: ...


class RetrievalTraceRepository(Protocol):
    """Persists ``RetrievalTrace`` records (``retrieval.retrieval_traces``) — the
    re-performable record of every hybrid search."""

    async def create(self, trace: RetrievalTrace) -> RetrievalTrace: ...

    async def get(self, trace_id: str) -> RetrievalTrace | None: ...

    async def list_for_engagement(
        self, engagement_id: str, *, limit: int = 50
    ) -> list[RetrievalTrace]: ...


class ChunkSearchIndex(Protocol):
    async def search(
        self, *, engagement_id: str, query: str, limit: int = 20
    ) -> list[SearchResult]: ...


class ChunkTextSource(Protocol):
    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]: ...

    async def get_chunk_detail(self, *, chunk_id: str) -> ChunkDetail | None: ...


class EmbeddingGenerator(Protocol):
    """Turns text into dense vectors. ``model_id`` identifies which model produced them — stored
    alongside every embedding as part of its composite primary key, so a model upgrade is a new
    column of data, never a destructive overwrite of the old model's embeddings."""

    model_id: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class ChunkVectorIndex(Protocol):
    async def upsert_embeddings(
        self,
        *,
        engagement_id: str,
        model_id: str,
        embeddings: list[tuple[str, list[float]]],
    ) -> int:
        """Stores ``(chunk_id, vector)`` pairs for the given model. Idempotent: re-embedding a
        chunk already embedded by this exact model is a no-op for that row (the composite primary
        key makes this a natural ``ON CONFLICT DO NOTHING``, the same idempotency discipline the
        anomaly scan already established). Returns the number of rows actually inserted, for
        callers that want to know."""
        ...

    async def search(
        self,
        *,
        engagement_id: str,
        model_id: str,
        query_embedding: list[float],
        limit: int = 20,
    ) -> list[SearchResult]: ...


class EmbeddingJobRepository(Protocol):
    """Persists ``EmbeddingJob`` records (``retrieval.embedding_jobs``) — the store behind the
    asynchronous embedding jobs. This context's own port, not a shared import, the same
    convention as every other repository port: the application layer depends only on this
    shape, and the Postgres adapter lives in ``infrastructure/``."""

    async def create(self, job: EmbeddingJob) -> EmbeddingJob: ...

    async def update(self, job: EmbeddingJob) -> EmbeddingJob: ...

    async def get(self, job_id: str) -> EmbeddingJob | None: ...

    async def list_for_document(self, document_id: str) -> list[EmbeddingJob]: ...

    async def list_for_engagement(self, engagement_id: str) -> list[EmbeddingJob]: ...
