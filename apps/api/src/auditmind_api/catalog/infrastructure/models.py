"""Catalog SQLAlchemy models — only the catalog's own table.

The datasets themselves live in other contexts' tables; the catalog reads them through
raw SQL in ``repository.PostgresCatalogSource`` and owns nothing but
``catalog.dataset_metadata``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, UUID, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from auditmind_api.shared.orm_base import Base


class DatasetMetadataModel(Base):
    """Human curation for one dataset in one engagement — owner, description, tags."""

    __tablename__ = "dataset_metadata"
    __table_args__ = {"schema": "catalog"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), nullable=False, index=True
    )
    dataset_key: Mapped[str] = mapped_column(String, nullable=False)
    owner: Mapped[str | None] = mapped_column(String, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
