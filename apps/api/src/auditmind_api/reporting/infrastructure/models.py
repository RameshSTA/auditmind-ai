"""SQLAlchemy ORM models for the ``reporting`` Postgres schema.

This is the only module in the reporting context allowed to know about SQLAlchemy — the same
"persistence model is not a domain entity" separation ``identity`` and ``ingestion`` already
established. Cross-context foreign keys (``identity.*``, ``ingestion.chunks``) are declared as
table-path strings, never by importing another context's ORM class.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from auditmind_api.shared.orm_base import Base


class FindingModel(Base):
    __tablename__ = "findings"
    __table_args__ = {"schema": "reporting"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    control_id: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft")
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disposition_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_model_alias: Mapped[str | None] = mapped_column(String, nullable=True)
    ai_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    ai_fallback_used: Mapped[bool] = mapped_column(nullable=False, default=False)


class FindingEvidenceModel(Base):
    __tablename__ = "finding_evidence"
    __table_args__ = {"schema": "reporting"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    finding_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reporting.findings.id"), nullable=False, index=True
    )
    # Denormalized, same convention as ingestion.chunks.engagement_id — keeps every RLS policy in
    # this schema a single-hop check rather than a join through `findings` just to enforce
    # isolation.
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.chunks.id"), nullable=False
    )
    citation_text: Mapped[str] = mapped_column(Text, nullable=False)
    # Wave A — image evidence: the image document behind the citation and
    # the cited span's bounding box on its page (JSONB, nullable — text
    # evidence and pre-Wave-A rows have neither).
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion.documents.id"), nullable=True
    )
    bbox: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReportModel(Base):
    __tablename__ = "reports"
    __table_args__ = {"schema": "reporting"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    generated_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id"), nullable=False
    )
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The rendered, evidence-cited Markdown document — snapshotted once at generation time, same
    # as `finding_ids` below, so a report's content never drifts if a finding's evidence changes
    # after the fact.
    body_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    # Null until the PDF is first exported (rendered lazily on request), then stable.
    exported_uri: Mapped[str | None] = mapped_column(String, nullable=True)
    # Approval state (Phase 5): a generated report starts as a draft; the
    # reviewer and review time are recorded here and in the audit trail.
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReportFindingModel(Base):
    """Junction table: which confirmed findings a given report snapshotted at generation time."""

    __tablename__ = "report_findings"
    __table_args__ = {"schema": "reporting"}

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reporting.reports.id"), primary_key=True
    )
    finding_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reporting.findings.id"), primary_key=True
    )
