"""Composition root — wiring that spans bounded contexts (PBC side).

This package sits *outside* every bounded context (and outside the
import-linter containers, exactly like ``auditmind_api.main``): it is the one
place allowed to know about two contexts at once, so it can adapt one
context's public service to another context's port. No bounded context
imports this package's internals back, and nothing in here contains business
logic of its own — only adapters and factories.

Why the PBC ingestion bridge lives here and nowhere else: ``pbc`` needs
Ingestion's pipeline (an accepted upload is chunked, embedded, searchable,
and linked to its request so the evidence is immediately citable in Ray and
findings), but the import-linter contract puts all contexts in one layer —
no context may import another. The port-only rule says a context that needs
another context's data defines its own minimal port; this adapter is the
implementation of that port, built where cross-context knowledge is allowed
to live: the composition root.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.ingestion.interface.dependencies import get_ingestion_service
from auditmind_api.pbc.application.services import PbcConfig, PbcService
from auditmind_api.pbc.infrastructure.blob_storage import LocalFilesystemBlobStorage
from auditmind_api.pbc.infrastructure.prescreener import HeuristicPrescreenClassifier
from auditmind_api.pbc.infrastructure.repository import PostgresPbcRepository
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.settings import Settings


class IngestionServiceDocumentIngester:
    """``DocumentIngester`` via ``IngestionService.ingest_document`` — the
    real pipeline, so an accepted PBC upload is chunked, embedded, and
    searchable exactly like a directly uploaded document. The returned
    document id is stored on the upload row, linking evidence to request."""

    def __init__(self, *, session: AsyncSession, settings: Settings) -> None:
        self._ingestion_service = get_ingestion_service(
            session=session, settings=settings, bearer_token=None
        )

    async def ingest_document(
        self,
        *,
        engagement_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        ingested_by: str,
    ) -> str:
        document = await self._ingestion_service.ingest_document(
            engagement_id=engagement_id,
            filename=filename,
            content=content,
            mime_type=mime_type,
            ingested_by=ingested_by,
        )
        return document.id


def build_pbc_service(*, session: AsyncSession, settings: Settings) -> PbcService:
    """Builds the PBC service with its ingestion bridge wired. The heuristic
    prescreener is always wired; the LLM leg is a deployment wiring step
    (see docs/pbc-portal-wave3.md), not a second bridge here."""
    return PbcService(
        repository=PostgresPbcRepository(session),
        classifier=HeuristicPrescreenClassifier(),
        ingester=IngestionServiceDocumentIngester(session=session, settings=settings),
        blob_storage=LocalFilesystemBlobStorage(Path(settings.blob_storage_root)),
        audit_recorder=PostgresAuditTrailRecorder(session),
        config=PbcConfig(
            magic_link_ttl_hours=settings.pbc_magic_link_ttl_hours,
            inbound_email_key=settings.pbc_inbound_email_key,
            inbound_email_address=settings.pbc_inbound_email_address,
            prescreen_confidence_threshold=settings.pbc_prescreen_confidence_threshold,
            agent_gateway_url=settings.pbc_agent_gateway_url,
            reminder_mail_configured=settings.pbc_reminder_mail_configured,
            max_upload_size_bytes=settings.max_upload_size_bytes,
        ),
    )
