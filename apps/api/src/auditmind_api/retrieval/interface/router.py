"""HTTP routes for the retrieval bounded context — keyword, semantic and RRF-fused hybrid
search, plus the synchronous and asynchronous document-embedding triggers."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query

from auditmind_api.identity.domain.entities import EngagementMembership
from auditmind_api.identity.interface.dependencies import require_engagement_member
from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import (
    ChunkDetail,
    EmbeddingJob,
    RetrievalTrace,
    SearchResult,
)
from auditmind_api.retrieval.interface.dependencies import (
    get_embedding_job_background_runner,
    get_retrieval_service,
)
from auditmind_api.shared.errors import NotFoundError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["retrieval"])


def _search_result_response(result: SearchResult) -> dict[str, object]:
    return {
        "chunk_id": result.chunk_id,
        "document_id": result.document_id,
        "text": result.text,
        "rank": result.rank,
    }


def _hybrid_search_result_response(result: SearchResult) -> dict[str, object]:
    return {
        **_search_result_response(result),
        "keyword_rank": result.keyword_rank,
        "semantic_rank": result.semantic_rank,
        "fused_score": result.fused_score,
        "rerank_score": result.rerank_score,
        "reranker": result.reranker,
    }


def _retrieval_trace_response(trace: RetrievalTrace) -> dict[str, object]:
    return {
        "trace_id": trace.id,
        "engagement_id": trace.engagement_id,
        "query": trace.query,
        "query_type": trace.query_type,
        "filters": trace.filters,
        "top_k": trace.top_k,
        "keyword_leg": [
            {
                "chunk_id": e.chunk_id,
                "document_id": e.document_id,
                "rank": e.rank,
                "score": e.score,
            }
            for e in trace.keyword_leg
        ],
        "semantic_leg": [
            {
                "chunk_id": e.chunk_id,
                "document_id": e.document_id,
                "rank": e.rank,
                "score": e.score,
            }
            for e in trace.semantic_leg
        ],
        "fused": [{"chunk_id": cid, "score": score} for cid, score in trace.fused],
        "reranked": [{"chunk_id": cid, "score": score} for cid, score in trace.reranked],
        "reranker": trace.reranker,
        "created_by": trace.created_by,
        "created_at": trace.created_at.isoformat() if trace.created_at else None,
    }


def _chunk_detail_response(detail: ChunkDetail) -> dict[str, object]:
    return {
        "chunk_id": detail.chunk_id,
        "document_id": detail.document_id,
        "engagement_id": detail.engagement_id,
        "text": detail.text,
        "char_start": detail.char_start,
        "char_end": detail.char_end,
        "unit_type": detail.unit_type,
        "unit_ref": detail.unit_ref,
        "page_number": detail.page_number,
        "line_start": detail.line_start,
        "line_end": detail.line_end,
    }


def _embedding_job_response(job: EmbeddingJob) -> dict[str, object]:
    return {
        "job_id": job.id,
        "document_id": job.document_id,
        "status": job.status.value,
        "embedded_count": job.embedded_count,
        "error": job.error,
        "retry_count": job.retry_count,
        "next_attempt_at": job.next_attempt_at.isoformat() if job.next_attempt_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


@router.get("/v1/engagements/{engagement_id}/search")
async def search_chunks(
    q: str = Query(min_length=1),
    limit: int = Query(default=20, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """The non-vector "keyword leg" of the Retrieval Agent — Postgres full-text search over
    ``ingestion.chunks``, scoped to this engagement. Ranked by ``ts_rank_cd`` over the generated
    ``search_vector`` column. See ``.../search/semantic`` for the vector-embedding leg."""
    results = await retrieval_service.search_chunks(
        engagement_id=membership.engagement_id, query=q, limit=limit
    )
    return [_search_result_response(r) for r in results]


@router.post(
    "/v1/engagements/{engagement_id}/documents/{document_id}/embeddings",
    status_code=201,
)
async def embed_document(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> dict[str, object]:
    """Generates and stores BGE-M3 embeddings for every chunk of a document — synchronous with
    the request rather than an asynchronous batch job. Prefer the async
    ``POST .../embeddings/jobs`` (202) for real use: the first embedding call in a fresh
    process loads the BGE-M3 model, which can take minutes, and the sync call holds the
    request open for all of it. Idempotent: chunks already embedded by this model are
    skipped, not re-embedded, so calling this twice on the same document is safe."""
    embedded_count = await retrieval_service.embed_document(
        engagement_id=membership.engagement_id, document_id=document_id
    )
    return {"document_id": document_id, "embedded_count": embedded_count}


@router.post(
    "/v1/engagements/{engagement_id}/documents/{document_id}/embeddings/jobs",
    status_code=202,
)
async def start_embedding_job(
    document_id: str,
    background_tasks: BackgroundTasks,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
    background_runner: Callable[..., Coroutine[Any, Any, None]] = Depends(
        get_embedding_job_background_runner
    ),
) -> dict[str, object]:
    """Starts an asynchronous embedding job for a document and returns immediately (202) with
    the job in ``pending`` — the embedding itself runs as a background task after the response,
    via the same idempotent embed path the synchronous ``POST .../embeddings`` uses. Poll
    ``GET .../embedding-jobs/{job_id}`` for the outcome; a re-run of an already-embedded
    document inserts 0 new rows and still succeeds.

    The background task runs on a *fresh* session opened by
    ``run_embedding_job_in_background`` — not on this request's session, which is closed
    once the 202 is sent (the original wiring reused the request's service and left jobs
    stuck in ``pending`` forever)."""
    job = await retrieval_service.start_embedding_job(
        engagement_id=membership.engagement_id, document_id=document_id
    )
    background_tasks.add_task(
        background_runner,
        job_id=job.id,
        engagement_id=membership.engagement_id,
        document_id=document_id,
        user_id=membership.user_id,
    )
    return {"job_id": job.id, "document_id": document_id, "status": job.status.value}


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/embedding-jobs")
async def list_embedding_jobs(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """Every embedding job ever started for one document, newest first — the history a user
    needs after navigating away from the page that started the job. Scoped to this
    engagement; a document from another engagement returns an empty list, never its jobs."""
    jobs = await retrieval_service.list_embedding_jobs(
        engagement_id=membership.engagement_id, document_id=document_id
    )
    return [_embedding_job_response(job) for job in jobs]


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/embedding-jobs/{job_id}")
async def get_embedding_job(
    document_id: str,
    job_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> dict[str, object]:
    """Returns one embedding job's status, inserted-row count and error (if it failed). A job
    id that does not exist — or belongs to another engagement or document — is a 404, never a
    leak of another engagement's job."""
    job = await retrieval_service.get_embedding_job(
        job_id=job_id, engagement_id=membership.engagement_id
    )
    if job is None or job.document_id != document_id:
        raise NotFoundError(f"Embedding job {job_id} not found.")
    return _embedding_job_response(job)


@router.get("/v1/engagements/{engagement_id}/embedding-jobs")
async def list_embedding_jobs_for_engagement(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """The engagement-wide embedding queue — every job for every document, newest first.
    The per-document list answers for a document a user is already looking at; this
    answers "what is stuck in the queue" for the whole engagement, including failed
    jobs and their retry state."""
    jobs = await retrieval_service.list_embedding_jobs_for_engagement(
        engagement_id=membership.engagement_id
    )
    return [_embedding_job_response(job) for job in jobs]


@router.post(
    "/v1/engagements/{engagement_id}/embedding-jobs/{job_id}/retry",
    status_code=202,
)
async def retry_embedding_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
    background_runner: Callable[..., Coroutine[Any, Any, None]] = Depends(
        get_embedding_job_background_runner
    ),
) -> dict[str, object]:
    """Retries a failed embedding job (202): the job goes back to ``pending`` with an
    exponential-backoff ``next_attempt_at`` recorded, and the embedding itself runs as
    a background task on a fresh session, exactly like a newly started job — a manual
    retry is a human overriding the backoff, so it runs now rather than waiting for
    ``next_attempt_at`` (which is the schedule a future automatic scheduler would
    follow). Only a failed job can be retried."""
    job = await retrieval_service.retry_embedding_job(
        job_id=job_id, engagement_id=membership.engagement_id
    )
    background_tasks.add_task(
        background_runner,
        job_id=job.id,
        engagement_id=membership.engagement_id,
        document_id=job.document_id,
        user_id=membership.user_id,
    )
    return {
        "job_id": job.id,
        "document_id": job.document_id,
        "status": job.status.value,
        "retry_count": job.retry_count,
        "next_attempt_at": job.next_attempt_at.isoformat() if job.next_attempt_at else None,
    }


@router.get("/v1/engagements/{engagement_id}/search/semantic")
async def search_semantic(
    q: str = Query(min_length=1),
    limit: int = Query(default=20, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """The vector-embedding leg of the Retrieval Agent — ranks chunks by cosine similarity
    between the query's BGE-M3 embedding and each stored chunk embedding, scoped to this
    engagement. Only chunks a prior call to
    ``.../documents/{id}/embeddings`` has embedded are searchable here; an unembedded
    engagement's evidence returns no results, not an error — the same "search what's been
    indexed" behavior the keyword leg already has (nothing errors if `ingestion.chunks` is
    empty either)."""
    results = await retrieval_service.search_semantic(
        engagement_id=membership.engagement_id, query=q, limit=limit
    )
    return [_search_result_response(r) for r in results]


@router.get("/v1/engagements/{engagement_id}/search/hybrid")
async def search_hybrid(
    q: str = Query(min_length=1),
    limit: int = Query(default=20, ge=1, le=100),
    k: int = Query(default=60, ge=1),
    rerank: bool = Query(default=True),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """The fused hybrid search — runs the keyword leg (``ts_rank_cd``) and the semantic leg
    (cosine similarity) and combines them with reciprocal rank fusion:
    ``fused_score(chunk) = sum over legs of 1 / (k + rank_position)`` with ``k = 60`` by
    default. Each item's ``rank`` is its fused score; ``keyword_rank`` / ``semantic_rank``
    are the chunk's 1-based positions in each leg (``null`` when absent from that leg). Both
    legs empty returns an empty list, not an error.

    The fused shortlist is then re-ordered by a cross-encoder reranker
    (``cross-encoder/ms-marco-MiniLM-L-6-v2``; ``rerank=false`` disables it, and a
    model-load failure degrades to the deterministic local lexical reranker — the
    ``reranker`` label on each result says which one actually scored it). Every
    search is persisted as a retrieval trace (``GET .../search/traces``) so a
    reviewer can re-perform it from the recorded legs, fusion scores and rerank
    scores."""
    results = await retrieval_service.search_hybrid(
        engagement_id=membership.engagement_id,
        query=q,
        limit=limit,
        k=k,
        rerank=rerank,
        created_by=membership.user_id,
    )
    return [_hybrid_search_result_response(r) for r in results]


@router.get("/v1/engagements/{engagement_id}/search/traces")
async def list_retrieval_traces(
    limit: int = Query(default=50, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """Every hybrid search this engagement ran, newest first — the re-performable
    record (query, filters, top-K, per-leg rankings, fusion and rerank scores)."""
    traces = await retrieval_service.list_retrieval_traces(
        engagement_id=membership.engagement_id, limit=limit
    )
    return [_retrieval_trace_response(t) for t in traces]


@router.get("/v1/engagements/{engagement_id}/search/traces/{trace_id}")
async def get_retrieval_trace(
    trace_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> dict[str, object]:
    """One retrieval trace by id — the full record of a single hybrid search."""
    trace = await retrieval_service.get_retrieval_trace(
        trace_id=trace_id, engagement_id=membership.engagement_id
    )
    if trace is None:
        raise NotFoundError(f"Retrieval trace {trace_id} not found.")
    return _retrieval_trace_response(trace)


@router.get("/v1/engagements/{engagement_id}/search/chunks/{chunk_id}")
async def get_search_chunk(
    chunk_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> dict[str, object]:
    """One chunk with its audit-unit provenance (unit, reference, page and line
    span) — the target of a citation click: the UI opens this chunk and
    highlights the cited span inside it."""
    detail = await retrieval_service.get_chunk_detail(
        chunk_id=chunk_id, engagement_id=membership.engagement_id
    )
    if detail is None:
        raise NotFoundError(f"Chunk {chunk_id} not found.")
    return _chunk_detail_response(detail)
