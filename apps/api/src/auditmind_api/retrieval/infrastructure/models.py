"""SQLAlchemy ORM model for the ``retrieval`` Postgres schema.

``chunk_embeddings`` is the first table this context owns — before it existed, this context only
ever read a column ``ingestion.chunks`` owns (``search_vector``). Registered on the shared
``Base`` (``shared/orm_base.py``) so Alembic autogenerate sees it, the same convention every other
context's ``infrastructure/models.py`` follows.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from auditmind_api.shared.orm_base import Base

# BGE-M3's dense output dimension — fixed by the model, matches the migration.
_EMBEDDING_DIM = 1024


class ChunkEmbeddingModel(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = {"schema": "retrieval"}

    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.chunks.id"), primary_key=True
    )
    model_id: Mapped[str] = mapped_column(String, primary_key=True)
    # Denormalized (also derivable via a join through ingestion.chunks) — the same "filter/scope
    # by engagement_id in one hop" convention every RLS-backed table in this codebase follows
    # (see ingestion.chunks' own model for the identical rationale).
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(_EMBEDDING_DIM), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EmbeddingJobModel(Base):
    """One asynchronous embedding run — the persisted form of the domain ``EmbeddingJob``.

    ``status`` is a plain string (``pending``/``running``/``succeeded``/``failed``), the same
    convention ``ingestion``'s ``DocumentModel.status`` already uses, rather than a Postgres
    enum — the status set is small and application-owned. ``embedded_count`` is the number
    of rows the run actually inserted; ``error`` is only set on failure.
    """

    __tablename__ = "embedding_jobs"
    __table_args__ = {"schema": "retrieval"}

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    embedded_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
