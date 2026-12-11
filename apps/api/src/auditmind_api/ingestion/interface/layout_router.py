"""HTTP routes for Wave 7 — layout-aware parsing: per-document layout,
vision second-reader results, the human review queue, and parser-backend
status.

Every route is membership-gated (``require_engagement_member``); document
reads additionally 404 when the document belongs to another engagement,
and resolving a review item is restricted to roles that may author
findings. Resolutions are audit-logged — resolving is a human judgement
on the record, never a silent accept.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.layout import LayoutParse, VisionReading
from auditmind_api.ingestion.infrastructure.vendor_parsers import parser_backend_status
from auditmind_api.ingestion.interface.dependencies import (
    get_audit_recorder,
    get_ingestion_service,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS
from auditmind_api.shared.settings import Settings, get_settings

router = APIRouter(tags=["ingestion-layout"])


def _layout_response(record: LayoutParse) -> dict[str, object]:
    return {
        "document_id": record.document_id,
        "backend": record.backend.value,
        "overall_confidence": record.overall_confidence,
        "has_handwriting": record.has_handwriting,
        "chart_estimate_count": record.chart_estimate_count,
        "vision_threshold": record.vision_threshold,
        "error": record.error,
        "pages": [page.to_dict() for page in record.parsed.pages],
    }


def _vision_response(reading: VisionReading) -> dict[str, object]:
    return {
        "id": reading.id,
        "document_id": reading.document_id,
        "page_number": reading.page_number,
        "status": reading.status.value,
        "model_alias": reading.model_alias,
        "llm_used": reading.llm_used,
        # Labelled as a second reading everywhere it is shown — never
        # ground truth. The UI renders this note beside the reading.
        "is_second_reading": True,
        "first_text": reading.first_text,
        "second_text": reading.second_text,
        "disagreements": [
            {
                "field_or_region": d.field_or_region,
                "first_value": d.first_value,
                "second_value": d.second_value,
                "note": d.note,
            }
            for d in reading.disagreements
        ],
        "note": reading.note,
        "created_at": reading.created_at.isoformat() if reading.created_at else None,
    }


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/layout")
async def get_document_layout(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> dict[str, object]:
    """The layout-aware parse of one document: per-page reading-order text,
    blocks and tables with per-cell bounding boxes + confidence, handwriting
    flags, and the overall confidence. A document from another engagement,
    or one with no layout parse (ingested before Wave 7, or with no layout
    parser wired), 404s rather than leaking its existence."""
    document = await ingestion_service.get_document(document_id)
    if document.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Document {document_id} not found.")
    record = await ingestion_service.get_layout_parse(document_id)
    return _layout_response(record)


@router.get("/v1/engagements/{engagement_id}/documents/{document_id}/vision-readings")
async def list_document_vision_readings(
    document_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> list[dict[str, object]]:
    """Every vision second-reader run recorded for one document, oldest
    first. Each reading is labelled a second reading, never ground truth;
    disagreements with the first reading are listed verbatim. A document
    with no low-confidence pages legitimately has no readings — an empty
    list, not an error."""
    document = await ingestion_service.get_document(document_id)
    if document.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Document {document_id} not found.")
    readings = await ingestion_service.list_vision_readings(document_id)
    return [_vision_response(r) for r in readings]


@router.get("/v1/engagements/{engagement_id}/parse-review-queue")
async def list_parse_review_queue(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
) -> list[dict[str, object]]:
    """The engagement's pending human review queue: every extracted value
    that may not auto-post — low confidence, handwriting, chart estimates,
    vision disagreements — with its reason, confidence, and source snippet
    so the reviewer can adjudicate from the queue itself."""
    items = await ingestion_service.list_review_queue(membership.engagement_id)
    return [item.to_dict() for item in items]


@router.post("/v1/engagements/{engagement_id}/parse-review-queue/{item_id}/resolve")
async def resolve_parse_review_item(
    item_id: str,
    body: dict[str, object],
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    audit_recorder: PostgresAuditTrailRecorder = Depends(get_audit_recorder),
) -> dict[str, object]:
    """Resolves one review-queue item with a human decision. ``resolution``
    is required free text ("confirmed", "corrected to …") — resolving is a
    judgement, never an automatic accept — and the resolution is
    audit-logged with the resolver. An item from another engagement 404s;
    an already-resolved item or an empty resolution is a 422."""
    resolution = body.get("resolution")
    if not isinstance(resolution, str) or not resolution.strip():
        raise ValidationError("A 'resolution' field (the human decision) is required.")
    item = await ingestion_service.resolve_review_item(
        engagement_id=membership.engagement_id,
        item_id=item_id,
        actor_id=str(user.id),
        resolution=resolution.strip(),
    )
    await audit_recorder.record(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        action="ingestion.parse_review_item_resolved",
        subject_type="parse_review_item",
        subject_id=item.id,
        before_state={"status": "pending"},
        after_state={
            "status": item.status.value,
            "resolution": item.resolution,
            "field_name": item.field_name,
            "reason": item.reason.value,
        },
    )
    return item.to_dict()


@router.get("/v1/engagements/{engagement_id}/parser-backends")
async def get_parser_backends(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Parser-backend status for the engagement: which backend is active,
    which are configured, and exactly what each missing one needs — plus
    the vision second-reader configuration (enabled, alias, threshold,
    whether a gateway is wired). Reports configuration only; it performs
    no live call and leaks no secret (no key or URL is returned)."""
    return {
        "backends": parser_backend_status(settings),
        "vision": {
            "enabled": settings.multimodal_vision_enabled,
            "model_alias": settings.multimodal_vision_alias,
            "fallback_alias": "audit-primary",
            "threshold": settings.multimodal_vision_threshold,
            "gateway_configured": bool(settings.multimodal_vision_gateway_url.strip()),
            "note": (
                "The vision second reader re-reads pages below the "
                "threshold through the Wave 1 router alias above. Its "
                "result is a second reading, never ground truth. No "
                "handwriting accuracy figure is published: a pilot on the "
                "client's own worst scans is required before promising "
                "accuracy."
            ),
        },
    }
