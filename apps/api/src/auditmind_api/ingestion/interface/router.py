"""HTTP routes for the ingestion bounded context — document upload, listing, and chunk reads."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

from auditmind_api.identity.domain.entities import EngagementMembership, EngagementRole, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.ingestion.application.formats import (
    SUPPORTED_MIME_TYPES,
    is_image_mime_type,
)
from auditmind_api.ingestion.application.services import (
    MAX_ARCHIVE_MEMBER_BYTES,
    MAX_ARCHIVE_MEMBERS,
    IngestionService,
)
from auditmind_api.ingestion.domain.entities import Document, PipelineRun
from auditmind_api.ingestion.infrastructure.connectors.myob import SCOPES as MYOB_SCOPES
from auditmind_api.ingestion.infrastructure.connectors.myob import MyobConnector
from auditmind_api.ingestion.infrastructure.connectors.xero import SCOPES as XERO_SCOPES
from auditmind_api.ingestion.infrastructure.connectors.xero import XeroConnector
from auditmind_api.ingestion.interface.dependencies import (
    enqueue_ingestion_run,
    get_audit_recorder,
    get_ingestion_service,
    get_myob_connector,
    get_xero_connector,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.shared.metrics import documents_ingested_total
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS
from auditmind_api.shared.settings import Settings, get_settings

router = APIRouter(tags=["ingestion"])


def _pipeline_run_response(run: PipelineRun) -> dict[str, object]:
    return {
        "id": run.id,
        "engagement_id": run.engagement_id,
        "document_id": run.document_id,
        "status": run.status.value,
        "stage": run.stage,
        "rows_in": run.rows_in,
        "rows_deduped": run.rows_deduped,
        "chunks_created": run.chunks_created,
        "error": run.error,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "archived": run.archived,
    }


@router.post("/v1/engagements/{engagement_id}/documents", status_code=201)
async def upload_document(
    request: Request,
    file: UploadFile,
    membership: EngagementMembership = Depends(require_engagement_member()),
    db_user: User = Depends(get_current_db_user),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    settings: Settings = Depends(get_settings),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Uploads a document to an engagement's evidence store.

    Membership is checked before a single byte of the file is read — an upload from a
    non-member fails on the cheapest possible check, not after storing or parsing anything.
    Images (PNG, JPG, WebP, TIFF, BMP), PDF, DOCX, XLSX, CSV, TXT, Markdown, HTML,
    EML and ZIP archives are all accepted through this one endpoint; an unsupported
    type fails loudly (422) with the type named, never as a silently empty document.
    The upload is audit-logged with filename, mime type and outcome.
    """
    content_length_header = request.headers.get("content-length")
    if content_length_header and int(content_length_header) > settings.max_upload_size_bytes:
        raise ValidationError(
            f"File exceeds the maximum upload size of {settings.max_upload_size_bytes} bytes."
        )

    content = await file.read()
    if len(content) > settings.max_upload_size_bytes:
        raise ValidationError(
            f"File exceeds the maximum upload size of {settings.max_upload_size_bytes} bytes."
        )

    document = await ingestion_service.ingest_document(
        engagement_id=membership.engagement_id,
        filename=file.filename or "unnamed",
        content=content,
        mime_type=file.content_type or "application/octet-stream",
        ingested_by=db_user.id,
    )
    documents_ingested_total.add(1, {"duplicate": document.duplicate_of is not None})
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(db_user.id),
        action="ingestion.document_uploaded",
        subject_type="document",
        subject_id=document.id,
        before_state=None,
        after_state={
            "original_filename": document.original_filename,
            "mime_type": document.mime_type,
            "status": document.status.value,
            "is_image": is_image_mime_type(document.mime_type),
        },
    )

    return {
        "id": document.id,
        "status": document.status.value,
        "original_filename": document.original_filename,
        "mime_type": document.mime_type,
        "is_image": is_image_mime_type(document.mime_type),
        "duplicate_of": document.duplicate_of,
    }


@router.post("/v1/engagements/{engagement_id}/documents/async", status_code=202)
async def upload_document_async(
    request: Request,
    file: UploadFile,
    membership: EngagementMembership = Depends(require_engagement_member()),
    db_user: User = Depends(get_current_db_user),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    settings: Settings = Depends(get_settings),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Stores the upload and returns 202 at once; a worker parses and chunks it
    (``scripts/run_worker.py``). Poll ``GET .../pipeline-runs/{run_id}`` for the outcome.
    Same size limit, format checks and audit trail as the synchronous upload; a duplicate
    returns the original document with ``run_id: null`` and queues nothing."""
    content_length_header = request.headers.get("content-length")
    if content_length_header and int(content_length_header) > settings.max_upload_size_bytes:
        raise ValidationError(
            f"File exceeds the maximum upload size of {settings.max_upload_size_bytes} bytes."
        )
    content = await file.read()
    if len(content) > settings.max_upload_size_bytes:
        raise ValidationError(
            f"File exceeds the maximum upload size of {settings.max_upload_size_bytes} bytes."
        )
    document, run = await ingestion_service.accept_document(
        engagement_id=membership.engagement_id,
        filename=file.filename or "unnamed",
        content=content,
        mime_type=file.content_type or "application/octet-stream",
        ingested_by=db_user.id,
    )
    if run is not None:
        await audit_recorder.record(
            engagement_id=membership.engagement_id,
            actor_id=str(db_user.id),
            action="ingestion.document_uploaded",
            subject_type="document",
            subject_id=document.id,
            before_state=None,
            after_state={
                "original_filename": document.original_filename,
                "mime_type": document.mime_type,
                "status": document.status.value,
                "is_image": is_image_mime_type(document.mime_type),
                "queued": True,
            },
        )
        await enqueue_ingestion_run(
            run_id=run.id, engagement_id=membership.engagement_id, user_id=str(db_user.id)
        )
    documents_ingested_total.add(1, {"duplicate": run is None})
    return {
        "id": document.id,
        "status": document.status.value,
        "original_filename": document.original_filename,
        "mime_type": document.mime_type,
        "is_image": is_image_mime_type(document.mime_type),
        "duplicate_of": document.id if run is None else None,
        "run_id": run.id if run is not None else None,
    }


@router.get("/v1/engagements/{engagement_id}/documents")
async def list_documents(
    membership: EngagementMembership = Depends(require_engagement_member()),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> list[dict[str, object]]:
    documents = await ingestion_service.list_documents(membership.engagement_id)
    return [
        {
            "id": d.id,
            "original_filename": d.original_filename,
            "status": d.status.value,
            "mime_type": d.mime_type,
            "is_image": is_image_mime_type(d.mime_type),
            "duplicate_of": d.duplicate_of,
        }
        for d in documents
    ]


@router.get("/v1/engagements/{engagement_id}/ingestion/supported-formats")
async def list_supported_formats(
    membership: EngagementMembership = Depends(require_engagement_member()),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """The formats the unified ingestion path accepts (Wave A): images,
    PDF, DOCX, XLSX, CSV, TXT, Markdown, HTML, EML and ZIP archives —
    plus the upload and archive limits. The upload card renders its
    file-picker ``accept`` list from this endpoint, so the UI can never
    offer a format the API would reject."""
    return {
        "mime_types": sorted(SUPPORTED_MIME_TYPES),
        "image_mime_types": sorted(
            mime_type for mime_type in SUPPORTED_MIME_TYPES if mime_type.startswith("image/")
        ),
        "max_upload_size_bytes": settings.max_upload_size_bytes,
        "max_archive_members": MAX_ARCHIVE_MEMBERS,
        "max_archive_member_bytes": MAX_ARCHIVE_MEMBER_BYTES,
    }


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/image")
async def get_document_image(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> dict[str, object]:
    """Image provenance for one image document: dimensions, format, EXIF
    metadata, deskew and photo-of-document flags, OCR confidence, and
    whether thumbnail/preview derivatives exist. A document from another
    engagement, or a document that is not an image (or was ingested
    before Wave A), 404s rather than leaking its existence."""
    document: Document = await ingestion_service.get_document(document_id)
    if document.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Document {document_id} not found.")
    asset = await ingestion_service.get_image_asset(document_id)
    return {
        "document_id": asset.document_id,
        "width": asset.width,
        "height": asset.height,
        "image_format": asset.image_format,
        "exif": asset.exif_json,
        "deskew_applied": asset.deskew_applied,
        "photo_of_document": asset.photo_of_document,
        "ocr_mean_confidence": asset.ocr_mean_confidence,
        "has_thumbnail": asset.thumbnail_uri is not None,
        "has_preview": asset.preview_uri is not None,
        "created_at": asset.created_at.isoformat(),
    }


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/preview")
async def get_document_preview(
    document_id: str,
    kind: str = Query(default="preview"),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> Response:
    """The thumbnail (``kind=thumbnail``, 320px long edge) or preview
    (``kind=preview``, 1280px) PNG for one image document — what the
    document viewer renders, with bounding-box highlights overlaid by
    the client from the layout parse. A document from another engagement
    404s; any other ``kind`` is a 422."""
    content, media_type = await ingestion_service.get_image_preview(
        document_id=document_id, engagement_id=membership.engagement_id, kind=kind
    )
    return Response(content=content, media_type=media_type)


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/archive-members")
async def list_archive_members(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> list[dict[str, object]]:
    """Every member of one uploaded ZIP archive, in archive order —
    including members that failed to ingest, with their reason. A
    document from another engagement 404s; a document that is not an
    archive legitimately has no members — an empty list, not an error."""
    document: Document = await ingestion_service.get_document(document_id)
    if document.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Document {document_id} not found.")
    members = await ingestion_service.list_archive_members(document_id)
    return [
        {
            "id": member.id,
            "member_filename": member.member_filename,
            "member_mime_type": member.member_mime_type,
            "member_sha256": member.member_sha256,
            "child_document_id": member.child_document_id,
            "status": member.status,
            "error": member.error,
            "created_at": member.created_at.isoformat(),
        }
        for member in members
    ]


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/chunks")
async def list_document_chunks(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member()),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> list[dict[str, object]]:
    """Lists a document's chunks.

    No explicit check here confirms ``document_id`` belongs to the ``engagement_id`` in the
    path beyond the membership check itself — if a caller passed a document id from an
    engagement they are *not* a member of, Row-Level Security on ``ingestion.chunks``
    returns zero rows regardless, since no membership row satisfies the policy's
    subquery for that engagement. The database, not this handler, is what actually prevents
    cross-engagement leakage here.
    """
    chunks = await ingestion_service.list_chunks(document_id)
    return [
        {
            "chunk_index": c.chunk_index,
            "text": c.text,
            "char_start": c.char_start,
            "char_end": c.char_end,
        }
        for c in chunks
    ]


@router.get("/v1/engagements/{engagement_id}/pipeline-runs")
async def list_pipeline_runs(
    include_archived: bool = Query(default=False),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> list[dict[str, object]]:
    """Lists an engagement's ingestion pipeline runs, newest first — the audit record of
    every upload, including duplicates (``rows_deduped == 1``) and failed parses.
    Archived runs are excluded unless ``include_archived`` is set."""
    runs = await ingestion_service.list_pipeline_runs(
        membership.engagement_id, include_archived=include_archived
    )
    return [_pipeline_run_response(r) for r in runs]


@router.post("/v1/engagements/{engagement_id}/pipeline-runs/{run_id}/rerun")
async def rerun_pipeline_run(
    run_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Re-runs one failed pipeline run from its stored blob. Idempotent: a succeeded
    or already-running run is returned unchanged (``was_rerun: false``) instead of
    duplicating work. The re-run is audit-logged."""
    run, was_rerun = await ingestion_service.rerun_pipeline_run(
        run_id=run_id, engagement_id=membership.engagement_id
    )
    if was_rerun:
        await audit_recorder.record(
            engagement_id=membership.engagement_id,
            actor_id=str(user.id),
            action="ingestion.pipeline_run_rerun",
            subject_type="pipeline_run",
            subject_id=run.id,
            before_state={"original_run_id": run_id},
            after_state={"status": run.status.value, "stage": run.stage},
        )
    return {"was_rerun": was_rerun, "run": _pipeline_run_response(run)}


@router.post("/v1/engagements/{engagement_id}/pipeline-runs/retention")
async def apply_pipeline_retention(
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(
        require_engagement_member(EngagementRole.COMPLIANCE_MANAGER, EngagementRole.CAE)
    ),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Applies the pipeline-run retention policy: runs older than ``retain_days``
    are archived, never deleted. In-flight runs are never archived. Restricted to
    Compliance Manager and CAE — retention changes what history stays visible."""
    retain_days = body.get("retain_days")
    if not isinstance(retain_days, int) or isinstance(retain_days, bool):
        raise ValidationError("retain_days must be an integer.")
    newly_archived, still_visible = await ingestion_service.apply_retention(
        engagement_id=membership.engagement_id, retain_days=retain_days
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="ingestion.pipeline_runs_retention_applied",
        subject_type="engagement",
        subject_id=membership.engagement_id,
        before_state=None,
        after_state={
            "retain_days": retain_days,
            "newly_archived": newly_archived,
            "still_visible": still_visible,
        },
    )
    return {
        "retain_days": retain_days,
        "newly_archived": newly_archived,
        "still_visible": still_visible,
    }


@router.get("/v1/engagements/{engagement_id}/pipeline-runs/{run_id}")
async def get_pipeline_run(
    run_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> dict[str, object]:
    """One pipeline run. A run from another engagement is not this engagement's run — it
    404s rather than leaking its existence (the RLS policy on ``ingestion.pipeline_runs``
    backs the same boundary at the database)."""
    run = await ingestion_service.get_pipeline_run(run_id)
    if run.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Pipeline run {run_id} not found.")
    return _pipeline_run_response(run)


@router.get("/v1/engagements/{engagement_id}/pipeline-runs/{run_id}/events")
async def stream_pipeline_run_events(
    run_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> StreamingResponse:
    """Server-sent events for one pipeline run — the streaming half of the
    Phase 6 perf pass. The panel used to poll the run list; now it opens
    this stream for a running run and updates that row from each event
    instead of re-fetching the whole list.

    Each event is the full run payload (same shape as ``get_pipeline_run``),
    sent only when something changed. The stream closes when the run reaches
    a terminal status, or after 60 seconds — a still-running run makes the
    client reconnect (``EventSource`` does that by itself) and pick up where
    it left off. The poll is one second, so the connection is never idle
    long enough for a proxy to close it. Same auth as the run read; a run
    from another engagement 404s before any event is sent.
    """

    async def event_source() -> AsyncIterator[str]:
        async for event in ingestion_service.stream_pipeline_run_events(
            run_id=run_id, engagement_id=membership.engagement_id
        ):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/extraction")
async def get_document_extraction(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> dict[str, object]:
    """The recorded invoice-extraction outcome for one document: per-field
    confidences, the routing decision (auto_post / review / reject), whether
    the document reached "verified", and any reconciliation failures. A
    document from another engagement, or one with no extraction record (not
    an invoice, or ingested before extraction records existed), 404s rather
    than leaking its existence."""
    document: Document = await ingestion_service.get_document(document_id)
    if document.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Document {document_id} not found.")
    record = await ingestion_service.get_extraction(document_id)
    return {
        "document_id": record.document_id,
        "document_type": record.document_type,
        "routing": record.routing.value,
        "routing_reasons": list(record.routing_reasons),
        "verified": record.verified,
        "reconciliation_passed": record.reconciliation_passed,
        "reconciliation_failures": list(record.reconciliation_failures),
        "fields": record.fields,
        "field_confidences": record.field_confidences,
        # Wave 7 — the source snippet beside every extracted value: page +
        # bounding box + exact span, with handwriting / chart-estimate flags
        # and the layout-aware routing. A field with no snippet is shown as
        # unsourced, never with a fabricated location.
        "field_sources": record.field_sources,
        "line_items": list(record.line_items),
        "created_at": record.created_at.isoformat(),
    }


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/lineage")
async def get_document_lineage(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> dict[str, object]:
    """Lineage for one document: the document itself (hash + status) and its chunks in
    order, with char offsets. Chunks only — this endpoint deliberately does not reach into
    retrieval's tables (embeddings) or any other context's data. A document from another
    engagement 404s rather than leaking its existence."""
    document: Document = await ingestion_service.get_document(document_id)
    if document.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Document {document_id} not found.")
    chunks = await ingestion_service.list_chunks(document_id)
    return {
        "document_id": document.id,
        "engagement_id": document.engagement_id,
        "original_filename": document.original_filename,
        "sha256_hash": document.sha256_hash,
        "mime_type": document.mime_type,
        "status": document.status.value,
        "duplicate_of": document.duplicate_of,
        "chunks": [
            {
                "id": c.id,
                "chunk_index": c.chunk_index,
                "text": c.text,
                "char_start": c.char_start,
                "char_end": c.char_end,
                "created_at": c.created_at.isoformat(),
            }
            for c in chunks
        ],
    }


# ---------------------------------------------------------------------------
# Accounting integrations: Xero + MYOB (Phase 1, item 9)
# ---------------------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/integrations/accounting")
async def get_accounting_integrations(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    xero: XeroConnector = Depends(get_xero_connector),
    myob: MyobConnector = Depends(get_myob_connector),
) -> dict[str, object]:
    """Reports the accounting-integration state for an engagement — honestly.

    This is a status read only: whether the deployment supplied OAuth2
    credentials for each provider (``configured``). Live sync itself lives
    on the real surfaces — ``POST /v1/engagements/{id}/accounting/{provider}/connect``,
    ``.../callback`` and ``.../sync`` (and ``/xero/*`` for the Xero-first
    flow) — not on any ``/integrations/*`` write route, which no longer
    exists. CSV/Excel import (``POST .../transactions/import-file``) is the
    other working ingestion path."""
    return {
        "providers": {
            "xero": {
                "configured": xero.is_configured,
                "live_sync": "not_wired",
                "scopes": list(XERO_SCOPES),
            },
            "myob": {
                "configured": myob.is_configured,
                "live_sync": "not_wired",
                "scopes": list(MYOB_SCOPES),
            },
        },
        "working_path": {
            "csv_excel_import": "POST /v1/engagements/{engagement_id}/transactions/import-file",
        },
    }
