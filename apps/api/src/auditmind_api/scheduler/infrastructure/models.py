"""SQLAlchemy ORM models for the ``scheduler`` Postgres schema.

This is the only module in the Scheduler context allowed to know about
SQLAlchemy. One table: ``scheduler.job_runs`` — the run history of the
scheduler entry point. ``engagement_id`` is nullable only for the retention
job, which enforces retention for every engagement in one pass; the RLS
policy therefore allows rows with a null engagement (they carry no
engagement data — kind, status and error only) and otherwise requires
engagement membership, the same subquery pattern as the earlier contexts.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from auditmind_api.shared.orm_base import Base


class SchedulerRunModel(Base):
    __tablename__ = "job_runs"
    __table_args__ = {"schema": "scheduler"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    engagement_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
