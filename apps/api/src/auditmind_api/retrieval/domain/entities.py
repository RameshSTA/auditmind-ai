"""Domain entities for the Retrieval context, covering both the keyword leg and the
vector-embedding leg.

Plain, framework-free dataclasses — the same convention every prior context established.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class EmbeddingJobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class EmbeddingJob:
    """One asynchronous embedding run for a single document — the job record behind
    ``POST .../documents/{id}/embeddings/jobs``. ``embedded_count`` is the number of rows the
    run actually inserted (0 on a re-run of an already-embedded document, by the same
    ON CONFLICT DO NOTHING idempotency the synchronous embed path already has); ``error`` is
    only set when ``status`` is ``FAILED``."""

    id: str
    engagement_id: str
    document_id: str
    status: EmbeddingJobStatus
    embedded_count: int = 0
    error: str | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class SearchResult:
    """A ranked chunk match. Shared by both the keyword leg (``rank`` is ``ts_rank_cd``, unbounded)
    and the vector-embedding leg (``rank`` is cosine similarity, roughly ``[-1, 1]``) — the two
    legs' scores are not on a comparable scale to each other, deliberately: hybrid ranking that
    would combine them is not buildable until both legs exist, so nothing here pretends the two
    are already unified.

    Fused (hybrid) results additionally carry ``keyword_rank`` / ``semantic_rank`` (each leg's
    1-based position, ``None`` when the chunk was not returned by that leg) and ``fused_score``
    (the reciprocal-rank-fusion score, which is also what ``rank`` holds for fused results).
    All three default to ``None`` so the keyword and semantic legs keep constructing plain
    ``SearchResult`` values exactly as before."""

    chunk_id: str
    document_id: str
    engagement_id: str
    text: str
    rank: float
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    fused_score: float | None = None


@dataclass(frozen=True)
class ChunkText:
    """The minimal shape this context needs from a chunk it does not own, to embed it — an id to
    key the resulting embedding row by, and the text to embed. Deliberately not `ingestion`'s own
    `Chunk` entity — a bounded context never imports another's domain model."""

    chunk_id: str
    text: str
