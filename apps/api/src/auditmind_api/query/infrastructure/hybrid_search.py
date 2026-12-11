"""Hybrid search for notebook cells — the same two legs the retrieval context uses.

Keyword leg: Postgres full-text search over ``ingestion.chunks.search_vector``
(``websearch_to_tsquery`` + ``ts_rank_cd``), the exact query the retrieval
context's ``PostgresFullTextSearchIndex`` runs. Semantic leg: pgvector cosine
similarity over ``retrieval.chunk_embeddings`` against a query embedding from the
shared BGE loader (``shared/embeddings.py``) — the same model the retrieval
context embeds with, loaded once per process. The two legs are fused with this
context's own RRF implementation (``domain/fusion.py``, same formula).

This is raw SQL over other contexts' tables, the same boundary the catalog
context already uses — the query context owns no chunk or embedding table of its
own, and importing retrieval's adapters would break the bounded-context rule.
"""

from __future__ import annotations

from pgvector.utils import Vector
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.query.domain.entities import HybridSearchResult
from auditmind_api.query.domain.fusion import fuse_rankings
from auditmind_api.shared.embeddings import MODEL_ID, embed_texts


class PostgresHybridSearch:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[HybridSearchResult]:
        keyword = await self._keyword_leg(engagement_id=engagement_id, query=query, limit=limit)
        semantic = await self._semantic_leg(engagement_id=engagement_id, query=query, limit=limit)
        return fuse_rankings(keyword, semantic, limit=limit)

    async def _keyword_leg(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[HybridSearchResult]:
        result = await self._session.execute(
            text(
                "SELECT id, document_id, text, "
                "       ts_rank_cd(search_vector, websearch_to_tsquery('english', :query)) AS rank "
                "FROM ingestion.chunks "
                "WHERE engagement_id = :engagement_id "
                "  AND search_vector @@ websearch_to_tsquery('english', :query) "
                "ORDER BY rank DESC "
                "LIMIT :limit"
            ),
            {"engagement_id": engagement_id, "query": query, "limit": limit},
        )
        return [
            HybridSearchResult(
                chunk_id=str(row.id),
                document_id=str(row.document_id),
                text=row.text,
                rank=float(row.rank),
            )
            for row in result.all()
        ]

    async def _semantic_leg(
        self, *, engagement_id: str, query: str, limit: int
    ) -> list[HybridSearchResult]:
        vectors = await embed_texts([query])
        query_vector = vectors[0]
        result = await self._session.execute(
            text(
                "SELECT c.id, c.document_id, c.text, "
                "       1 - (ce.embedding <=> CAST(:query_vector AS vector)) AS rank "
                "FROM retrieval.chunk_embeddings ce "
                "JOIN ingestion.chunks c ON c.id = ce.chunk_id "
                "WHERE ce.engagement_id = :engagement_id "
                "  AND ce.model_id = :model_id "
                "ORDER BY ce.embedding <=> CAST(:query_vector AS vector) "
                "LIMIT :limit"
            ),
            {
                "engagement_id": engagement_id,
                "query_vector": Vector(query_vector).to_text(),
                "model_id": MODEL_ID,
                "limit": limit,
            },
        )
        return [
            HybridSearchResult(
                chunk_id=str(row.id),
                document_id=str(row.document_id),
                text=row.text,
                rank=float(row.rank),
            )
            for row in result.all()
        ]
