"""Postgres adapter for the ``RetrievalTraceRepository`` port — one row per hybrid
search in ``retrieval.retrieval_traces``. Legs/fused/reranked are stored as JSONB
(the trace is a write-once audit record, never queried by leg contents), so the
repository round-trips the domain dataclasses through plain dicts.
"""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.retrieval.domain.entities import (
    RetrievalTrace,
    RetrievalTraceLegEntry,
)


def _leg_to_dict(entry: RetrievalTraceLegEntry) -> dict[str, object]:
    return {
        "chunk_id": entry.chunk_id,
        "document_id": entry.document_id,
        "rank": entry.rank,
        "score": entry.score,
    }


def _leg_from_dict(raw: dict[str, object]) -> RetrievalTraceLegEntry:
    return RetrievalTraceLegEntry(
        chunk_id=str(raw["chunk_id"]),
        document_id=str(raw["document_id"]),
        rank=int(cast(int, raw["rank"])),
        score=float(cast(float, raw["score"])),
    )


class PostgresRetrievalTraceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, trace: RetrievalTrace) -> RetrievalTrace:
        await self._session.execute(
            text(
                "INSERT INTO retrieval.retrieval_traces "
                "(id, engagement_id, query, query_type, filters, top_k, keyword_leg, "
                " semantic_leg, fused, reranked, reranker, created_by) "
                "VALUES (:id, :engagement_id, :query, :query_type, :filters, :top_k, "
                " :keyword_leg, :semantic_leg, :fused, :reranked, :reranker, :created_by)"
            ),
            {
                "id": trace.id,
                "engagement_id": trace.engagement_id,
                "query": trace.query,
                "query_type": trace.query_type,
                "filters": trace.filters,
                "top_k": trace.top_k,
                "keyword_leg": [_leg_to_dict(e) for e in trace.keyword_leg],
                "semantic_leg": [_leg_to_dict(e) for e in trace.semantic_leg],
                "fused": [[cid, score] for cid, score in trace.fused],
                "reranked": [[cid, score] for cid, score in trace.reranked],
                "reranker": trace.reranker,
                "created_by": trace.created_by,
            },
        )
        return trace

    async def get(self, trace_id: str) -> RetrievalTrace | None:
        result = await self._session.execute(
            text("SELECT * FROM retrieval.retrieval_traces WHERE id = :id"),
            {"id": trace_id},
        )
        row = result.mappings().first()
        return _row_to_trace(row) if row is not None else None

    async def list_for_engagement(
        self, engagement_id: str, *, limit: int = 50
    ) -> list[RetrievalTrace]:
        result = await self._session.execute(
            text(
                "SELECT * FROM retrieval.retrieval_traces "
                "WHERE engagement_id = :engagement_id "
                "ORDER BY created_at DESC LIMIT :limit"
            ),
            {"engagement_id": engagement_id, "limit": limit},
        )
        return [_row_to_trace(row) for row in result.mappings().all()]


def _row_to_trace(row: object) -> RetrievalTrace:
    mapping = cast(dict[str, Any], row)
    return RetrievalTrace(
        id=str(mapping["id"]),
        engagement_id=str(mapping["engagement_id"]),
        query=str(mapping["query"]),
        query_type=str(mapping["query_type"]),
        filters=dict(mapping["filters"] or {}),
        top_k=int(mapping["top_k"]),
        keyword_leg=tuple(_leg_from_dict(e) for e in (mapping["keyword_leg"] or [])),
        semantic_leg=tuple(_leg_from_dict(e) for e in (mapping["semantic_leg"] or [])),
        fused=tuple((str(cid), float(score)) for cid, score in (mapping["fused"] or [])),
        reranked=tuple(
            (str(cid), (float(score) if score is not None else None))
            for cid, score in (mapping["reranked"] or [])
        ),
        reranker=mapping["reranker"],
        created_by=str(mapping["created_by"]) if mapping["created_by"] else None,
        created_at=mapping["created_at"],
    )
