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
    # Retry bookkeeping: how many times this job has been retried, and the earliest
    # time the next attempt may run (exponential backoff, 2^retries minutes capped
    # at 60). A job that has never failed has retry_count 0 and no next attempt.
    retry_count: int = 0
    next_attempt_at: datetime | None = None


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
    # Rerank stage (Wave 2, item 1): the score the reranker assigned this chunk for
    # this query, and which reranker produced it — ``cross-encoder/...`` for the real
    # cross-encoder, ``local-lexical`` for the deterministic fallback. ``None`` when
    # the result was never reranked (single-leg search, or reranking disabled).
    rerank_score: float | None = None
    reranker: str | None = None


@dataclass(frozen=True)
class ChunkDetail:
    """One chunk with its audit-unit provenance — what the citation click
    returns: the chunk text plus the page/line span and unit reference, so the
    UI can open the chunk and highlight the cited span."""

    chunk_id: str
    document_id: str
    engagement_id: str
    text: str
    char_start: int
    char_end: int
    unit_type: str | None = None
    unit_ref: str | None = None
    page_number: int | None = None
    line_start: int | None = None
    line_end: int | None = None


@dataclass(frozen=True)
class RerankedResult:
    """One candidate with its reranker score — the service maps this back onto the
    ``SearchResult`` it came from (``rerank_score`` + ``reranker`` label)."""

    chunk_id: str
    score: float


@dataclass(frozen=True)
class RetrievalTraceLegEntry:
    """One chunk as one leg returned it — the raw material a reviewer re-performs
    the search from. ``score`` is the leg's own raw score (``ts_rank_cd`` for the
    keyword leg, cosine similarity for the semantic leg); ``rank`` is its 1-based
    position in that leg."""

    chunk_id: str
    document_id: str
    rank: int
    score: float


@dataclass(frozen=True)
class RetrievalTrace:
    """The persisted record of ONE hybrid search, so a reviewer can re-perform it.

    ``query`` is the question as asked; ``query_type`` is the classifier's label
    (``exact_number`` vs ``conceptual`` — see ``application/query_types.py``);
    ``filters`` are the engagement/document filters applied; ``top_k`` is the
    limit the caller asked for; ``keyword_leg`` / ``semantic_leg`` are the raw
    per-leg rankings; ``fused`` is the RRF order (chunk id → fused score);
    ``reranked`` is the final order (chunk id → reranker score); ``reranker`` is
    the label of the reranker that produced it (or ``None`` when reranking was
    disabled). ``created_by`` is the user who ran the search. Nothing here is
    derived after the fact — the service records the trace from the exact lists
    the legs returned, in the same call that returns the results.
    """

    id: str
    engagement_id: str
    query: str
    query_type: str
    filters: dict[str, str]
    top_k: int
    keyword_leg: tuple[RetrievalTraceLegEntry, ...]
    semantic_leg: tuple[RetrievalTraceLegEntry, ...]
    fused: tuple[tuple[str, float], ...]
    reranked: tuple[tuple[str, float | None], ...]
    reranker: str | None
    created_by: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class ChunkText:
    """The minimal shape this context needs from a chunk it does not own, to embed it — an id to
    key the resulting embedding row by, and the text to embed. Deliberately not `ingestion`'s own
    `Chunk` entity — a bounded context never imports another's domain model."""

    chunk_id: str
    text: str
