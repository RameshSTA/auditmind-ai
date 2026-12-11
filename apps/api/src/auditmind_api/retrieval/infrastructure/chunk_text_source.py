"""Adapter for the ``ChunkTextSource`` port: reads a document's chunks' text from
``ingestion.chunks`` without importing ``ingestion``'s ORM model (same raw-SQL boundary convention
as ``reporting/infrastructure/chunk_lookup.py`` and this context's own ``search_index.py``).
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.retrieval.domain.entities import ChunkDetail, ChunkText


class PostgresChunkTextSource:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_chunk_texts(self, *, document_id: str) -> list[ChunkText]:
        result = await self._session.execute(
            text(
                "SELECT id, text FROM ingestion.chunks "
                "WHERE document_id = :document_id "
                "ORDER BY chunk_index"
            ),
            {"document_id": document_id},
        )
        return [ChunkText(chunk_id=str(row.id), text=row.text) for row in result.all()]

    async def get_chunk_detail(self, *, chunk_id: str) -> ChunkDetail | None:
        """One chunk with its audit-unit provenance (Wave 2, item 1) — the
        citation click's target. Reads ``ingestion.chunks`` directly (same
        raw-SQL boundary convention as the rest of this file)."""
        result = await self._session.execute(
            text(
                "SELECT id, document_id, engagement_id, text, char_start, char_end, "
                " unit_type, unit_ref, page_number, line_start, line_end "
                "FROM ingestion.chunks WHERE id = :chunk_id"
            ),
            {"chunk_id": chunk_id},
        )
        row = result.mappings().first()
        if row is None:
            return None
        return ChunkDetail(
            chunk_id=str(row["id"]),
            document_id=str(row["document_id"]),
            engagement_id=str(row["engagement_id"]),
            text=str(row["text"]),
            char_start=int(row["char_start"]),
            char_end=int(row["char_end"]),
            unit_type=row["unit_type"],
            unit_ref=row["unit_ref"],
            page_number=row["page_number"],
            line_start=row["line_start"],
            line_end=row["line_end"],
        )
