"""FastAPI dependencies wiring the Ingestion context into the request lifecycle."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.ingestion.application.exceptions import ParserNotConfiguredError
from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.ports import LayoutParser
from auditmind_api.ingestion.infrastructure.connectors import AccountingConnectorConfig
from auditmind_api.ingestion.infrastructure.connectors.myob import MyobConnector
from auditmind_api.ingestion.infrastructure.connectors.xero import XeroConnector
from auditmind_api.ingestion.infrastructure.image_processing import PillowImageInspector
from auditmind_api.ingestion.infrastructure.local_blob_storage import LocalFilesystemBlobStorage
from auditmind_api.ingestion.infrastructure.parsers import default_parser_router
from auditmind_api.ingestion.infrastructure.repository import (
    PostgresArchiveMemberRepository,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresExtractionRepository,
    PostgresImageAssetRepository,
    PostgresLayoutParseRepository,
    PostgresParseReviewItemRepository,
    PostgresPipelineRunRepository,
    PostgresVisionReadingRepository,
)
from auditmind_api.ingestion.infrastructure.vendor_parsers import default_layout_parser
from auditmind_api.ingestion.infrastructure.vision_reader import GatewayVisionSecondReader
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.auth import get_optional_bearer_token
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.outbox import add_event
from auditmind_api.shared.settings import Settings, get_settings


def _layout_parser_for(settings: Settings) -> LayoutParser | None:
    """Builds the deployment's configured layout parser. A misconfigured
    vendor backend (unknown name, missing API key) degrades to *no layout
    parser* rather than failing every upload at wiring time: layout parsing
    is an enhancement, and the plain-text parse + chunking must keep
    working. The misconfiguration stays visible — the parser-backends
    status endpoint reports exactly what is missing, and documents
    ingested while it is missing simply have no layout parse."""
    try:
        return default_layout_parser(settings)
    except ParserNotConfiguredError:
        return None


def build_ingestion_service(
    session: AsyncSession, settings: Settings, bearer_token: str | None
) -> IngestionService:
    return IngestionService(
        document_repository=PostgresDocumentRepository(session),
        chunk_repository=PostgresChunkRepository(session),
        blob_storage=LocalFilesystemBlobStorage(Path(settings.blob_storage_root)),
        parser_router=default_parser_router(),
        pipeline_run_recorder=PostgresPipelineRunRepository(session),
        extraction_repository=PostgresExtractionRepository(session),
        layout_parser=_layout_parser_for(settings),
        vision_reader=GatewayVisionSecondReader(
            enabled=settings.multimodal_vision_enabled,
            model_alias=settings.multimodal_vision_alias,
            gateway_url=settings.multimodal_vision_gateway_url,
            # The caller's own token, forwarded to the orchestrator vision
            # endpoint (Wave 8) — it validates the same token independently.
            # None (e.g. a background job with no request token) means the
            # gateway leg goes out unauthenticated and reports UNAVAILABLE.
            bearer_token=bearer_token,
        ),
        layout_parse_repository=PostgresLayoutParseRepository(session),
        vision_reading_repository=PostgresVisionReadingRepository(session),
        review_item_repository=PostgresParseReviewItemRepository(session),
        vision_threshold=settings.multimodal_vision_threshold,
        image_inspector=PillowImageInspector(),
        image_asset_repository=PostgresImageAssetRepository(session),
        archive_member_repository=PostgresArchiveMemberRepository(session),
    )


def get_ingestion_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    bearer_token: str | None = Depends(get_optional_bearer_token),
) -> IngestionService:
    return build_ingestion_service(session, settings, bearer_token)


INGESTION_QUEUE = "ingestion"


async def enqueue_ingestion_run(*, run_id: str, engagement_id: str, user_id: str) -> None:
    """Durable job for ``scripts/run_worker.py``; ``dedupe_key`` is the run id."""
    from auditmind_api.shared.jobs import get_job_queue

    await get_job_queue().enqueue(
        INGESTION_QUEUE,
        {"run_id": run_id, "engagement_id": engagement_id, "user_id": user_id},
        max_attempts=3,
        dedupe_key=run_id,
    )


async def handle_ingestion_queue_job(job: Any) -> None:
    """Worker handler: parses and chunks one queued upload on a fresh session bound to the
    uploader's RLS context. The vision second reader needs the request token, which a worker
    does not have, so it reports UNAVAILABLE (same as any other background job)."""
    from auditmind_api.shared.database import get_session_factory, set_rls_user_context
    from auditmind_api.shared.jobs import PermanentJobError

    try:
        run_id = str(job.payload["run_id"])
        engagement_id = str(job.payload["engagement_id"])
        user_id = str(job.payload["user_id"])
    except KeyError as exc:
        raise PermanentJobError(f"missing payload field {exc}") from exc
    async with get_session_factory()() as session:
        await set_rls_user_context(session, user_id=user_id)
        service = build_ingestion_service(session, get_settings(), None)
        run = await service.process_queued_document(run_id=run_id, engagement_id=engagement_id)
        await add_event(
            session,
            "ingestion.document_processed",
            {
                "run_id": run.id,
                "document_id": run.document_id,
                "engagement_id": engagement_id,
                "status": run.status.value,
            },
        )
        await session.commit()


def get_audit_recorder(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresAuditTrailRecorder:
    return PostgresAuditTrailRecorder(session)


def get_xero_connector(
    settings: Settings = Depends(get_settings),
) -> XeroConnector:
    """Builds the Xero client from settings. Unconfigured (no credentials)
    still builds fine — the connector refuses at call time, not at wiring
    time, so the status endpoint can report "not configured" instead of 500ing."""
    return XeroConnector(
        AccountingConnectorConfig(
            client_id=settings.xero_client_id,
            client_secret=settings.xero_client_secret,
            redirect_uri=settings.xero_redirect_uri,
        )
    )


def get_myob_connector(
    settings: Settings = Depends(get_settings),
) -> MyobConnector:
    return MyobConnector(
        AccountingConnectorConfig(
            client_id=settings.myob_client_id,
            client_secret=settings.myob_client_secret,
            redirect_uri=settings.myob_redirect_uri,
        )
    )
