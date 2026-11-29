"""HTTP routes for the retrieval bounded context — keyword, semantic and RRF-fused hybrid
search, plus the synchronous and asynchronous document-embedding triggers."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query

from auditmind_api.identity.domain.entities import EngagementMembership
from auditmind_api.identity.interface.dependencies import require_engagement_member
from auditmind_api.retrieval.application.services import RetrievalService
from auditmind_api.retrieval.domain.entities import EmbeddingJob, SearchResult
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
    }


def _embedding_job_response(job: EmbeddingJob) -> dict[str, object]:
    return {
        "job_id": job.id,
        "document_id": job.document_id,
        "status": job.status.value,
        "embedded_count": job.embedded_count,
        "error": job.error,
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
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    retrieval_service: RetrievalService = Depends(get_retrieval_service),
) -> list[dict[str, object]]:
    """The fused hybrid search — runs the keyword leg (``ts_rank_cd``) and the semantic leg
    (cosine similarity) and combines them with reciprocal rank fusion:
    ``fused_score(chunk) = sum over legs of 1 / (k + rank_position)`` with ``k = 60`` by
    default. Each item's ``rank`` is its fused score; ``keyword_rank`` / ``semantic_rank``
    are the chunk's 1-based positions in each leg (``null`` when absent from that leg). Both
    legs empty returns an empty list, not an error."""
    results = await retrieval_service.search_hybrid(
        engagement_id=membership.engagement_id, query=q, limit=limit, k=k
    )
    return [_hybrid_search_result_response(r) for r in results]
