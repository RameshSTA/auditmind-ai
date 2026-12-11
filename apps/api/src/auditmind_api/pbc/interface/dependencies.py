"""FastAPI dependencies wiring the PBC context into the request lifecycle.

This factory builds the service *without* its ingestion bridge (the
composition root wires that — see ``auditmind_api.composition.pbc_bridges``,
the same pattern as the Xero Risk bridges): a service built by this factory
fails closed with ``PbcBridgeNotWiredError`` (503) if an accept tries to
ingest, instead of silently skipping the RAG feed. Blob staging uses the
local filesystem adapter behind this context's own ``UploadBlobStorage``
port — a real Azure adapter later is a new file, not a design change.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.pbc.application.services import PbcConfig, PbcService
from auditmind_api.pbc.domain.magic_link import hash_magic_link_token
from auditmind_api.pbc.infrastructure.blob_storage import LocalFilesystemBlobStorage
from auditmind_api.pbc.infrastructure.prescreener import HeuristicPrescreenClassifier
from auditmind_api.pbc.infrastructure.repository import PostgresPbcRepository
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.settings import Settings, get_settings


async def set_pbc_token_context(
    token: str,
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Binds ``app.pbc_token_hash`` for the remainder of the current
    transaction — the second half of the portal's RLS story (see the
    migration). The raw token never reaches the database; only its hash
    does. Must be declared before the service dependency on portal routes
    so the setting is bound before any repository query runs."""
    await session.execute(
        text("SELECT set_config('app.pbc_token_hash', :token_hash, true)"),
        {"token_hash": hash_magic_link_token(token)},
    )


def get_pbc_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> PbcService:
    """Builds the service. The heuristic prescreener is always wired (no
    network, no keys); the LLM leg is wired by the deployment when
    ``AUDITMIND_PBC_AGENT_GATEWAY_URL`` is set — see
    docs/pbc-portal-wave3.md. The ingestion bridge is None here — the
    application factory wires it (see the module docstring)."""
    return PbcService(
        repository=PostgresPbcRepository(session),
        classifier=HeuristicPrescreenClassifier(),
        ingester=None,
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
