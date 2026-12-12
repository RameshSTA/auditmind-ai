"""SQLAlchemy ORM models for the ``ingestion`` Postgres schema.

This is the only module in the ingestion context allowed to know about SQLAlchemy — the same
"persistence model is not a domain entity" separation the identity context already
established.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Computed, DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from auditmind_api.shared.orm_base import Base


class ImageAssetModel(Base):
    """Image-specific provenance for one image document (Wave A). One row
    per image document, ``document_id`` unique: re-ingesting upserts the
    row, so the latest provenance is always the one on file."""

    __tablename__ = "image_assets"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, unique=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    image_format: Mapped[str] = mapped_column(String(16), nullable=False)
    exif_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    thumbnail_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    preview_uri: Mapped[str | None] = mapped_column(String(512), nullable=True)
    deskew_applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    photo_of_document: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ocr_mean_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ArchiveMemberModel(Base):
    """One member of an uploaded ZIP archive (Wave A). Append-only: every
    member is a row, including members that failed to ingest."""

    __tablename__ = "archive_members"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    parent_document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, index=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    member_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    member_mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    member_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    child_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PipelineRunModel(Base):
    """One row per ``IngestionService.ingest_document`` call — the persisted audit record of
    the pipeline run. ``document_id`` is nullable because the run is created before its
    document row exists (and stays null if storage fails before the document is created).
    """

    __tablename__ = "pipeline_runs"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String, nullable=False, default="running")
    stage: Mapped[str] = mapped_column(String, nullable=False, default="received")
    rows_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_deduped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DocumentModel(Base):
    __tablename__ = "documents"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    source_connector: Mapped[str] = mapped_column(String, nullable=False, default="manual_upload")
    original_filename: Mapped[str] = mapped_column(String, nullable=False)
    storage_uri: Mapped[str] = mapped_column(String, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="received")
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=True
    )
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    ingested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id"), nullable=False
    )


class ChunkModel(Base):
    __tablename__ = "chunks"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, index=True
    )
    # Denormalized (also derivable via a join through documents) — kept directly on the row so
    # every RLS policy and query filter in this schema follows the same "filter/scope by
    # engagement_id in one hop" convention, without a join being required just to enforce
    # isolation.
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(String, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    # Audit-unit provenance (Wave 2, item 1) — nullable: chunks created before
    # this landed have no recorded unit/page/line span.
    unit_type: Mapped[str | None] = mapped_column(String, nullable=True)
    unit_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Generated, GIN-indexed column backing full-text search (the "keyword leg" of retrieval) —
    # computed by Postgres from `text` on every insert, never written by application code. Mapped
    # here purely for schema documentation/consistency; only the `retrieval` context's raw-SQL
    # adapter ever reads it (see that context's `infrastructure/search_index.py`), matching the
    # "no bounded context imports another's ORM model" convention even though `retrieval` reads a
    # column `ingestion` owns.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', text)", persisted=True), nullable=False
    )


class ExtractionModel(Base):
    """One recorded invoice-extraction outcome per document (Phase 1, item 1).

    ``document_id`` is unique: re-running extraction upserts the row, so the
    latest routing decision is always the one on file. ``fields`` holds the
    extracted scalar values as JSON (dates/Decimals serialised to strings),
    ``field_confidences`` the per-field confidence behind ``routing``,
    ``line_items`` the extracted lines, and ``reconciliation_failures`` the
    failing check details — the audit record of why a document did or did not
    reach ``verified``. Append-mostly: no UPDATE grant beyond the upsert path
    (the repository writes via ``merge``), no delete path at all.
    """

    __tablename__ = "extractions"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, unique=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    document_type: Mapped[str] = mapped_column(String, nullable=False, default="invoice")
    routing: Mapped[str] = mapped_column(String, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reconciliation_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reconciliation_failures: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    field_confidences: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    line_items: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    routing_reasons: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    # Wave 7 — source snippet beside every extracted value: per-field
    # ``{"page_number", "bbox", "text", "block_kind", "is_handwriting",
    # "is_chart_estimate", "routing"}``. Empty for records created before
    # Wave 7 landed; a missing snippet is a gap, never a fabricated source.
    field_sources: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LayoutParseModel(Base):
    """One recorded layout-aware parse per document (Wave 7). ``document_id``
    is unique: re-parsing upserts the row, so the latest parse is always
    the one on file. ``layout_json`` is the full ``ParsedDocument`` serialised
    (pages, blocks, tables, confidences); the scalar columns are the
    routing rollups, indexed for the review queue. Append-mostly: no UPDATE
    grant beyond the upsert path, no delete path at all."""

    __tablename__ = "layout_parses"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, unique=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    backend: Mapped[str] = mapped_column(String, nullable=False, default="local")
    overall_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    has_handwriting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    chart_estimate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vision_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=0.80)
    layout_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VisionReadingModel(Base):
    """One vision second-reader run over one page (Wave 7). Append-only:
    a page re-read twice has two rows — a second reading is a measurement,
    never edited. SELECT/INSERT grants only."""

    __tablename__ = "vision_readings"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, index=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    model_alias: Mapped[str] = mapped_column(String, nullable=False, default="")
    llm_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    first_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    second_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    disagreements: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ParseReviewItemModel(Base):
    """One item in the human review queue (Wave 7). Created by the ingestion
    service at parse time; resolving one is a human decision recorded with
    the resolver. Items are never deleted — a resolved item stays on file
    as the record of the decision. SELECT/INSERT + UPDATE (status,
    resolution, resolved_by, resolved_at) only."""

    __tablename__ = "parse_review_items"
    __table_args__ = {"schema": "ingestion"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=False, index=True
    )
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    item_kind: Mapped[str] = mapped_column(String, nullable=False)
    field_name: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str] = mapped_column(String, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    snippet_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
