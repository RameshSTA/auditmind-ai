"""HTTP routes for the PBC Client Portal context.

Two surfaces share one service:

* **Auditor routes** (``/v1/engagements/{id}/pbc/...``) — engagement
  membership + role, re-checked against the database on every call, like
  every other context. Writes need ``CAN_AUTHOR_FINDINGS``; reads need
  ``CAN_READ_FINDINGS``.
* **Client portal routes** (``/v1/pbc/portal/{token}/...``) — no JWT, no
  login, no engagement membership: the magic-link token *is* the credential.
  The service resolves it and scopes every read/write to that link's
  assignee email, so a client sees only their own items. An unknown,
  expired, or revoked token is a 401 with one message for all three cases.
* **Inbound email** (``POST /v1/pbc/inbound-email``) — the deployment's mail
  service calls it with an HMAC signature; unconfigured means 503.

Every mutating route writes an audit event through the service. Uploads are
multipart; the prescreen runs on arrival and its result — verdict,
confidence, extracted fields with source snippets, gaps — is returned with
the upload, so the client sees immediately what is missing.
"""

from __future__ import annotations

import base64
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Request, UploadFile

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.pbc.application.exceptions import PbcInvalidTokenError
from auditmind_api.pbc.application.services import PbcService
from auditmind_api.pbc.domain.entities import (
    MagicLink,
    PbcComment,
    PbcReminder,
    PbcRequest,
    PbcTemplate,
    PbcUpload,
    PrescreenResult,
    ReminderKind,
    RequestPriority,
    UploadVia,
)
from auditmind_api.pbc.interface.dependencies import (
    get_pbc_service,
    set_pbc_token_context,
)
from auditmind_api.pbc.interface.schemas import (
    CommentBody,
    CreateMagicLinkBody,
    CreateRequestBody,
    CreateTemplateBody,
    InboundEmailBody,
    RejectPrescreenBody,
    RollForwardBody,
    ScheduleReminderBody,
    WaiveRequestBody,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["pbc-portal"])


def _request_response(request: PbcRequest) -> dict[str, object]:
    today = date.today()
    return {
        "id": request.id,
        "engagement_id": request.engagement_id,
        "period_label": request.period_label,
        "title": request.title,
        "description": request.description,
        "document_type_expected": request.document_type_expected,
        "assignee_name": request.assignee_name,
        "assignee_email": request.assignee_email,
        "due_date": request.due_date.isoformat() if request.due_date else None,
        "status": request.status.value,
        "effective_status": request.effective_status(today).value,
        "priority": request.priority.value,
        "waived_reason": request.waived_reason,
        "created_at": request.created_at.isoformat() if request.created_at else None,
    }


def _upload_response(upload: PbcUpload) -> dict[str, object]:
    return {
        "id": upload.id,
        "request_id": upload.request_id,
        "engagement_id": upload.engagement_id,
        "filename": upload.filename,
        "mime_type": upload.mime_type,
        "sha256_hash": upload.sha256_hash,
        "version_number": upload.version_number,
        "uploaded_via": upload.uploaded_via.value,
        "document_id": upload.document_id,
        "is_current": upload.is_current,
        "created_at": upload.created_at.isoformat() if upload.created_at else None,
    }


def _prescreen_response(prescreen: PrescreenResult) -> dict[str, object]:
    return {
        "id": prescreen.id,
        "upload_id": prescreen.upload_id,
        "request_id": prescreen.request_id,
        "engagement_id": prescreen.engagement_id,
        "verdict": prescreen.verdict.value,
        "confidence": prescreen.confidence,
        "model_alias": prescreen.model_alias,
        "llm_used": prescreen.llm_used,
        "extracted_fields": [
            {
                "field": field.field,
                "value": field.value,
                "source_snippet": field.source_snippet,
                "confidence": field.confidence,
            }
            for field in prescreen.extracted_fields
        ],
        "gaps": prescreen.gaps,
        "reasoning": prescreen.reasoning,
        "status": prescreen.status.value,
        "needs_human_review": prescreen.needs_human_review,
        "reviewed_by": prescreen.reviewed_by,
        "reviewed_at": prescreen.reviewed_at.isoformat() if prescreen.reviewed_at else None,
        "created_at": prescreen.created_at.isoformat() if prescreen.created_at else None,
    }


def _comment_response(comment: PbcComment) -> dict[str, object]:
    return {
        "id": comment.id,
        "request_id": comment.request_id,
        "author_kind": comment.author_kind,
        "author_label": comment.author_label,
        "body": comment.body,
        "created_at": comment.created_at.isoformat() if comment.created_at else None,
    }


def _reminder_response(reminder: PbcReminder) -> dict[str, object]:
    return {
        "id": reminder.id,
        "request_id": reminder.request_id,
        "kind": reminder.kind.value,
        "scheduled_for": reminder.scheduled_for.isoformat(),
        "status": reminder.status.value,
        "sent_at": reminder.sent_at.isoformat() if reminder.sent_at else None,
    }


def _magic_link_response(link: MagicLink) -> dict[str, object]:
    # The token hash is never returned — the plaintext token is shown once,
    # at creation, and never again.
    return {
        "id": link.id,
        "engagement_id": link.engagement_id,
        "assignee_email": link.assignee_email,
        "assignee_name": link.assignee_name,
        "expires_at": link.expires_at.isoformat(),
        "revoked": link.revoked,
        "last_used_at": link.last_used_at.isoformat() if link.last_used_at else None,
    }


def _template_response(template: PbcTemplate) -> dict[str, object]:
    return {
        "id": template.id,
        "engagement_id": template.engagement_id,
        "name": template.name,
        "period_label": template.period_label,
        "items": [
            {
                "title": item.title,
                "document_type_expected": item.document_type_expected,
                "priority": item.priority.value,
                "due_offset_days": item.due_offset_days,
                "description": item.description,
            }
            for item in template.items
        ],
        "created_at": template.created_at.isoformat() if template.created_at else None,
    }


async def _read_upload_file(file: UploadFile) -> tuple[str, bytes, str]:
    filename = (file.filename or "").strip()
    content = await file.read()
    mime_type = file.content_type or "application/octet-stream"
    return filename, content, mime_type


def _priority(value: str) -> RequestPriority:
    return RequestPriority(value.strip().lower())


# --- auditor: setup + requests ---------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/pbc/setup")
async def get_pbc_setup(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    """The setup checklist: what is configured here vs what the deployment
    must still provide (mail service for reminders/inbound email, agent
    gateway URL for the LLM prescreen leg). The full steps are in
    docs/pbc-portal-wave3.md; this endpoint returns the deployment-specific
    values so the UI can show them next to the checklist."""
    view = service.setup()
    return {
        "engagement_id": membership.engagement_id,
        "inbound_email_configured": view.inbound_email_configured,
        "inbound_email_address": view.inbound_email_address,
        "inbound_email_steps": [
            "Point the deployment's mail service at POST /v1/pbc/inbound-email "
            "with the x-pbc-signature HMAC header (key: "
            "AUDITMIND_PBC_INBOUND_EMAIL_KEY).",
            "Set AUDITMIND_PBC_INBOUND_EMAIL_ADDRESS to the address clients "
            "forward files to (e.g. pbc@auditmind.example).",
            "The hook accepts only forwards from the request's assignee — "
            "anything else is rejected, not filed.",
        ],
        "prescreen_mode": view.prescreen_mode,
        "prescreen_model_alias": view.prescreen_model_alias,
        "prescreen_confidence_threshold": view.prescreen_confidence_threshold,
        "prescreen_llm_steps": [
            "Set AUDITMIND_PBC_AGENT_GATEWAY_URL to the agent-orchestrator "
            "gateway to run the prescreen through the Wave 1 audit-cheap "
            "alias (Haiku 5.5 / GPT-6 Luna). Until then the deterministic "
            "heuristic runs and every result says llm_used: false.",
        ],
        "ingestion_wired": view.ingestion_wired,
        "reminder_mail_configured": view.reminder_mail_configured,
        "reminder_mail_steps": [
            "Wire a mail service (SMTP or provider API) and set "
            "AUDITMIND_PBC_REMINDER_MAIL_CONFIGURED=1. Until then, "
            "run-due lists due reminders but never marks them sent.",
        ],
        "magic_link_ttl_hours": view.magic_link_ttl_hours,
        "client_seats": (
            "Client seats are free: a client needs no account and no "
            "engagement membership — a magic link is their access."
        ),
    }


@router.get("/v1/engagements/{engagement_id}/pbc/requests")
async def list_pbc_requests(
    engagement_id: str,
    period_label: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    requests = await service.list_requests(
        engagement_id=membership.engagement_id, period_label=period_label
    )
    return {"requests": [_request_response(r) for r in requests]}


@router.post("/v1/engagements/{engagement_id}/pbc/requests")
async def create_pbc_request(
    body: CreateRequestBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    request = await service.create_request(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        period_label=body.period_label,
        title=body.title,
        description=body.description,
        document_type_expected=body.document_type_expected,
        assignee_name=body.assignee_name,
        assignee_email=body.assignee_email,
        due_date=body.due_date,
        priority=_priority(body.priority),
    )
    return _request_response(request)


@router.get("/v1/engagements/{engagement_id}/pbc/requests/{request_id}")
async def get_pbc_request(
    request_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    request = await service.get_request(request_id)
    if request.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Evidence request {request_id} not found.")
    return _request_response(request)


@router.post("/v1/engagements/{engagement_id}/pbc/requests/{request_id}/waive")
async def waive_pbc_request(
    request_id: str,
    body: WaiveRequestBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    request = await service.waive_request(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        request_id=request_id,
        reason=body.reason,
    )
    return _request_response(request)


@router.get("/v1/engagements/{engagement_id}/pbc/completeness")
async def get_pbc_completeness(
    engagement_id: str,
    period_label: str | None = None,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    completeness = await service.completeness(
        engagement_id=membership.engagement_id, period_label=period_label
    )
    return {
        "engagement_id": completeness.engagement_id,
        "period_label": completeness.period_label,
        "total": completeness.total,
        "received": completeness.received,
        "outstanding": completeness.outstanding,
        "overdue": completeness.overdue,
        "waived": completeness.waived,
        "percent_complete": completeness.percent_complete,
    }


# --- auditor: uploads + prescreen review queue ------------------------------------


@router.post("/v1/engagements/{engagement_id}/pbc/requests/{request_id}/upload")
async def upload_pbc_file(
    request_id: str,
    file: UploadFile,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    filename, content, mime_type = await _read_upload_file(file)
    recorded = await service.upload(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        request_id=request_id,
        filename=filename,
        content=content,
        mime_type=mime_type,
        via=UploadVia.PORTAL,
    )
    return {
        "upload": _upload_response(recorded.upload),
        "prescreen": _prescreen_response(recorded.prescreen),
        "auto_accepted": recorded.auto_accepted,
    }


@router.get("/v1/engagements/{engagement_id}/pbc/requests/{request_id}/uploads")
async def list_pbc_uploads(
    request_id: str,
    include_superseded: bool = False,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    uploads = await service.list_uploads(
        engagement_id=membership.engagement_id,
        request_id=request_id,
        include_superseded=include_superseded,
    )
    return {"uploads": [_upload_response(u) for u in uploads]}


@router.get("/v1/engagements/{engagement_id}/pbc/prescreens/review-queue")
async def get_prescreen_review_queue(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    queue = await service.review_queue(engagement_id=membership.engagement_id)
    return {
        "queue": [_prescreen_response(p) for p in queue],
        "count": len(queue),
        "note": (
            "Every item here needs a human decision. A prescreen is never "
            "auto-accepted below the confidence threshold or with a verdict "
            "other than a confident match."
        ),
    }


@router.post("/v1/engagements/{engagement_id}/pbc/prescreens/{prescreen_id}/accept")
async def accept_prescreen(
    prescreen_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    """Human accept: ingests the upload into the RAG corpus (chunked,
    embedded, searchable, linked to its request) and marks the request
    received. Fails closed (503) when the ingestion bridge is not wired."""
    prescreen = await service.accept_prescreen(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        prescreen_id=prescreen_id,
    )
    return _prescreen_response(prescreen)


@router.post("/v1/engagements/{engagement_id}/pbc/prescreens/{prescreen_id}/reject")
async def reject_prescreen(
    prescreen_id: str,
    body: RejectPrescreenBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    prescreen = await service.reject_prescreen(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        prescreen_id=prescreen_id,
        reason=body.reason,
    )
    return _prescreen_response(prescreen)


# --- auditor: comments ---------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/pbc/requests/{request_id}/comments")
async def list_pbc_comments(
    request_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    comments = await service.list_comments(
        engagement_id=membership.engagement_id, request_id=request_id
    )
    return {"comments": [_comment_response(c) for c in comments]}


@router.post("/v1/engagements/{engagement_id}/pbc/requests/{request_id}/comments")
async def add_pbc_comment(
    request_id: str,
    body: CommentBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    comment = await service.add_comment(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        actor_label=user.display_name or user.email or "Auditor",
        request_id=request_id,
        body=body.body,
    )
    return _comment_response(comment)


# --- auditor: templates / roll-forward -------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/pbc/templates")
async def list_pbc_templates(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    templates = await service.list_templates(engagement_id=membership.engagement_id)
    return {"templates": [_template_response(t) for t in templates]}


@router.post("/v1/engagements/{engagement_id}/pbc/templates")
async def create_pbc_template(
    body: CreateTemplateBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    template = await service.create_template_from_period(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        name=body.name,
        period_label=body.period_label,
        new_period_label=body.new_period_label,
    )
    return _template_response(template)


@router.post("/v1/engagements/{engagement_id}/pbc/templates/{template_id}/roll-forward")
async def roll_forward_template(
    template_id: str,
    body: RollForwardBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    requests = await service.roll_forward(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        template_id=template_id,
        period_label=body.period_label,
        due_date=body.due_date,
    )
    return {
        "requests": [_request_response(r) for r in requests],
        "count": len(requests),
        "note": (
            "Drafts: the assignee is blank — set the client for each request "
            "before the client sees them."
        ),
    }


# --- auditor: magic links ---------------------------------------------------------------


@router.post("/v1/engagements/{engagement_id}/pbc/magic-links")
async def create_pbc_magic_link(
    body: CreateMagicLinkBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    issued = await service.create_magic_link(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        assignee_email=body.assignee_email,
        assignee_name=body.assignee_name,
    )
    response = _magic_link_response(issued.link)
    # The plaintext token is returned exactly once, here — never stored,
    # never logged, never returned again.
    response["token"] = issued.token
    response["url_path"] = issued.url_path
    return response


@router.get("/v1/engagements/{engagement_id}/pbc/magic-links")
async def list_pbc_magic_links(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    links = await service.list_magic_links(engagement_id=membership.engagement_id)
    return {"magic_links": [_magic_link_response(link) for link in links]}


@router.post("/v1/engagements/{engagement_id}/pbc/magic-links/{link_id}/revoke")
async def revoke_pbc_magic_link(
    link_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    link = await service.revoke_magic_link(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        link_id=link_id,
    )
    return _magic_link_response(link)


# --- auditor: reminders -------------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/pbc/reminders")
async def list_pbc_reminders(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    reminders = await service.list_reminders(engagement_id=membership.engagement_id)
    return {"reminders": [_reminder_response(r) for r in reminders]}


@router.post("/v1/engagements/{engagement_id}/pbc/requests/{request_id}/reminders")
async def schedule_pbc_reminder(
    request_id: str,
    body: ScheduleReminderBody,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    reminder = await service.schedule_reminder(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        request_id=request_id,
        kind=ReminderKind(body.kind),
        scheduled_for=body.scheduled_for,
    )
    return _reminder_response(reminder)


@router.post("/v1/engagements/{engagement_id}/pbc/reminders/run-due")
async def run_due_pbc_reminders(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    """Runs due reminders. With no mail service configured the due
    reminders are listed and left scheduled — never marked sent for mail
    that never went out."""
    outcome: dict[str, Any] = await service.run_due_reminders(
        engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return outcome


# --- client portal (magic link — no login) ---------------------------------------------------


@router.get("/v1/pbc/portal/{token}/requests")
async def portal_list_requests(
    token: str,
    _token_context: None = Depends(set_pbc_token_context),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    """The client's own items only — the link's assignee email scopes every
    row. Another client's items and the auditor's internal work are never
    in this response."""
    link, requests = await service.portal_requests(token=token)
    return {
        "assignee_email": link.assignee_email,
        "assignee_name": link.assignee_name,
        "engagement_id": link.engagement_id,
        "requests": [_request_response(r) for r in requests],
    }


@router.get("/v1/pbc/portal/{token}/completeness")
async def portal_completeness(
    token: str,
    _token_context: None = Depends(set_pbc_token_context),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    completeness = await service.portal_completeness(token=token)
    return {
        "total": completeness.total,
        "received": completeness.received,
        "outstanding": completeness.outstanding,
        "overdue": completeness.overdue,
        "waived": completeness.waived,
        "percent_complete": completeness.percent_complete,
    }


@router.get("/v1/pbc/portal/{token}/requests/{request_id}/comments")
async def portal_list_comments(
    token: str,
    request_id: str,
    _token_context: None = Depends(set_pbc_token_context),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    comments = await service.portal_list_comments(token=token, request_id=request_id)
    return {"comments": [_comment_response(c) for c in comments]}


@router.post("/v1/pbc/portal/{token}/requests/{request_id}/comments")
async def portal_add_comment(
    token: str,
    request_id: str,
    body: CommentBody,
    _token_context: None = Depends(set_pbc_token_context),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    comment = await service.portal_add_comment(token=token, request_id=request_id, body=body.body)
    return _comment_response(comment)


@router.get("/v1/pbc/portal/{token}/requests/{request_id}/uploads")
async def portal_list_uploads(
    token: str,
    request_id: str,
    _token_context: None = Depends(set_pbc_token_context),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    """All versions of the client's own uploads — v2 replaces v1 as current,
    but the old version stays retrievable here."""
    uploads = await service.portal_list_uploads(token=token, request_id=request_id)
    return {"uploads": [_upload_response(u) for u in uploads]}


@router.post("/v1/pbc/portal/{token}/requests/{request_id}/upload")
async def portal_upload_file(
    token: str,
    request_id: str,
    file: UploadFile,
    _token_context: None = Depends(set_pbc_token_context),
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    filename, content, mime_type = await _read_upload_file(file)
    recorded = await service.portal_upload(
        token=token,
        request_id=request_id,
        filename=filename,
        content=content,
        mime_type=mime_type,
    )
    return {
        "upload": _upload_response(recorded.upload),
        "prescreen": _prescreen_response(recorded.prescreen),
        "auto_accepted": recorded.auto_accepted,
        "note": (
            "Your file was received and checked on arrival. "
            "If anything is missing or looks wrong, it is flagged above "
            "and an auditor will review it."
            if not recorded.auto_accepted
            else "Your file was received, checked, and accepted."
        ),
    }


# --- inbound email (mail-service hook) ------------------------------------------------------


@router.post("/v1/pbc/inbound-email")
async def pbc_inbound_email(
    body: InboundEmailBody,
    request: Request,
    service: PbcService = Depends(get_pbc_service),
) -> dict[str, object]:
    """Email-forwarded uploads. The mail service signs the raw body with the
    HMAC key (``x-pbc-signature`` header); an unverifiable delivery is
    rejected (401) and unconfigured means 503 naming the settings. The
    sender must be the request's assignee."""
    payload = await request.body()
    signature = request.headers.get("x-pbc-signature", "")
    if not service.verify_inbound_email(payload=payload, signature=signature):
        raise PbcInvalidTokenError(
            "The inbound-email signature could not be verified (or no "
            "inbound-email key is configured) — delivery rejected."
        )
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except Exception as exc:
        raise ValidationError("content_base64 is not valid base64.") from exc
    recorded = await service.inbound_email_upload(
        request_id=body.request_id,
        from_email=body.from_email,
        filename=body.filename,
        content=content,
        mime_type=body.mime_type,
    )
    return {
        "status": "accepted",
        "upload": _upload_response(recorded.upload),
        "prescreen": _prescreen_response(recorded.prescreen),
        "auto_accepted": recorded.auto_accepted,
    }
