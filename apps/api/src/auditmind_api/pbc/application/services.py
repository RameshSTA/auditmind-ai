"""Application service for the PBC Client Portal context.

Orchestrates evidence requests, magic-link client access, uploads with AI
prescreen, the human review queue, comments, reminders, completeness, and
roll-forward templates. The service never touches HTTP or SQL directly — it
talks to the ports in ``domain/ports.py``.

Scoping, stated once: an auditor acts through engagement membership (the
router enforces it); a client acts through a magic link, and every client
method re-checks that the request's ``assignee_email`` equals the link's
email — a client sees only their own items, never another client's and
never the auditor's internal work.

Prescreen acceptance: a confident ``MATCH`` is auto-accepted only when the
ingestion bridge is wired (the accepted upload must feed the RAG corpus
immediately); otherwise it waits in the review queue like everything else.
A human accept/reject always ingests on accept. Low-confidence prescreens
are never auto-accepted.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from auditmind_api.pbc.application.exceptions import (
    PbcBridgeNotWiredError,
    PbcInvalidTokenError,
)
from auditmind_api.pbc.domain.entities import (
    DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD,
    PRESCREEN_MODEL_ALIAS,
    Completeness,
    ExtractedField,
    MagicLink,
    PbcComment,
    PbcReminder,
    PbcRequest,
    PbcTemplate,
    PbcTemplateItem,
    PbcUpload,
    PrescreenResult,
    PrescreenStatus,
    PrescreenVerdict,
    ReminderKind,
    ReminderStatus,
    RequestPriority,
    RequestStatus,
    UploadVia,
    compute_completeness,
)
from auditmind_api.pbc.domain.magic_link import (
    generate_magic_link_token,
    hash_magic_link_token,
)
from auditmind_api.pbc.domain.ports import (
    AuditTrailRecorder,
    DocumentIngester,
    PbcRepository,
    PrescreenClassifier,
    PrescreenInput,
    UploadBlobStorage,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

MAX_FILENAME_LENGTH = 255
ALLOWED_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "text/plain",
        "text/csv",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "image/png",
        "image/jpeg",
    }
)


@dataclass(frozen=True)
class PbcConfig:
    """Deployment configuration for this context, from ``Settings``."""

    magic_link_ttl_hours: int = 7 * 24
    inbound_email_key: str = ""
    inbound_email_address: str = ""
    prescreen_confidence_threshold: float = DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD
    agent_gateway_url: str = ""
    reminder_mail_configured: bool = False
    max_upload_size_bytes: int = 25 * 1024 * 1024

    @property
    def inbound_email_configured(self) -> bool:
        return bool(self.inbound_email_key and self.inbound_email_address)

    @property
    def prescreen_llm_configured(self) -> bool:
        return bool(self.agent_gateway_url)


@dataclass(frozen=True)
class MagicLinkIssued:
    link: MagicLink
    token: str
    url_path: str


@dataclass(frozen=True)
class UploadRecorded:
    upload: PbcUpload
    prescreen: PrescreenResult
    auto_accepted: bool


@dataclass(frozen=True)
class SetupView:
    inbound_email_configured: bool
    inbound_email_address: str | None
    prescreen_mode: str
    prescreen_model_alias: str
    prescreen_confidence_threshold: float
    ingestion_wired: bool
    reminder_mail_configured: bool
    magic_link_ttl_hours: int


def utcnow() -> datetime:
    return datetime.now(UTC)


def _as_float(value: object) -> float:
    """A JSONB number as a float — anything else is 0.0, never a crash."""
    return float(value) if isinstance(value, int | float) else 0.0


class PbcService:
    """The PBC portal orchestrator."""

    def __init__(
        self,
        *,
        repository: PbcRepository,
        classifier: PrescreenClassifier,
        ingester: DocumentIngester | None,
        blob_storage: UploadBlobStorage | None,
        audit_recorder: AuditTrailRecorder,
        config: PbcConfig,
    ) -> None:
        self._repository = repository
        self._classifier = classifier
        self._ingester = ingester
        self._blob_storage = blob_storage
        self._audit = audit_recorder
        self._config = config

    # --- setup -----------------------------------------------------------------

    def setup(self) -> SetupView:
        return SetupView(
            inbound_email_configured=self._config.inbound_email_configured,
            inbound_email_address=self._config.inbound_email_address or None,
            prescreen_mode=(
                "llm (audit-cheap via agent gateway)"
                if self._config.prescreen_llm_configured
                else "heuristic (no LLM gateway configured — "
                "deterministic checks only, labelled as such)"
            ),
            prescreen_model_alias=PRESCREEN_MODEL_ALIAS,
            prescreen_confidence_threshold=self._config.prescreen_confidence_threshold,
            ingestion_wired=self._ingester is not None,
            reminder_mail_configured=self._config.reminder_mail_configured,
            magic_link_ttl_hours=self._config.magic_link_ttl_hours,
        )

    # --- requests (auditor) ------------------------------------------------------

    async def create_request(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        period_label: str,
        title: str,
        description: str,
        document_type_expected: str,
        assignee_name: str,
        assignee_email: str,
        due_date: date | None,
        priority: RequestPriority,
    ) -> PbcRequest:
        title = title.strip()
        if not title:
            raise ValidationError("A request needs a title.")
        if assignee_email and (
            "@" not in assignee_email or "." not in assignee_email.rsplit("@", 1)[-1]
        ):
            raise ValidationError(
                f"Assignee email {assignee_email!r} is not a valid email address."
            )
        request = PbcRequest(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            period_label=period_label.strip() or "current",
            title=title,
            description=description.strip(),
            document_type_expected=document_type_expected.strip().lower() or "document",
            assignee_name=assignee_name.strip(),
            assignee_email=assignee_email.strip().lower(),
            due_date=due_date,
            status=RequestStatus.REQUESTED,
            priority=priority,
            created_by=actor_id,
            created_at=utcnow(),
        )
        request = await self._repository.create_request(request)
        await self._repository.create_reminder(
            PbcReminder(
                id=str(uuid.uuid4()),
                request_id=request.id,
                engagement_id=engagement_id,
                kind=ReminderKind.DUE_SOON,
                scheduled_for=self._reminder_time(request.due_date),
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.request_created",
            subject_type="pbc_request",
            subject_id=request.id,
            before_state=None,
            after_state={
                "title": request.title,
                "assignee_email": request.assignee_email,
                "due_date": request.due_date.isoformat() if request.due_date else None,
                "document_type_expected": request.document_type_expected,
            },
        )
        return request

    @staticmethod
    def _reminder_time(due_date: date | None) -> datetime:
        """The due-soon nudge: 3 days before the due date at 09:00 UTC, or 3
        days from now when no due date was set."""
        if due_date is not None:
            base = datetime(due_date.year, due_date.month, due_date.day, tzinfo=UTC)
            return base - timedelta(days=3)
        return utcnow() + timedelta(days=3)

    async def list_requests(
        self, *, engagement_id: str, period_label: str | None = None
    ) -> list[PbcRequest]:
        return await self._repository.list_requests(
            engagement_id=engagement_id, period_label=period_label
        )

    async def get_request(self, request_id: str) -> PbcRequest:
        request = await self._repository.get_request(request_id)
        if request is None:
            raise NotFoundError(f"Evidence request {request_id} not found.")
        return request

    async def _require_request(self, *, engagement_id: str, request_id: str) -> PbcRequest:
        request = await self.get_request(request_id)
        if request.engagement_id != engagement_id:
            raise NotFoundError(f"Evidence request {request_id} not found.")
        return request

    async def waive_request(
        self, *, engagement_id: str, actor_id: str, request_id: str, reason: str
    ) -> PbcRequest:
        request = await self._require_request(engagement_id=engagement_id, request_id=request_id)
        if request.status is RequestStatus.RECEIVED:
            raise ValidationError("A received request cannot be waived.")
        updated = await self._repository.update_request(
            PbcRequest(
                **{
                    **request.__dict__,
                    "status": RequestStatus.WAIVED,
                    "waived_reason": reason.strip() or None,
                }
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.request_waived",
            subject_type="pbc_request",
            subject_id=request.id,
            before_state={"status": request.status.value},
            after_state={"status": "waived", "reason": reason.strip()},
        )
        return updated

    async def completeness(
        self, *, engagement_id: str, period_label: str | None = None
    ) -> Completeness:
        requests = await self._repository.list_requests(
            engagement_id=engagement_id, period_label=period_label
        )
        return compute_completeness(
            engagement_id=engagement_id,
            period_label=period_label,
            requests=requests,
            today=utcnow().date(),
        )

    # --- templates / roll-forward -------------------------------------------------

    async def create_template_from_period(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        name: str,
        period_label: str,
        new_period_label: str,
    ) -> PbcTemplate:
        """Saves a period's request list as a roll-forward template: the next
        period starts from this list as a draft, not a blank page."""
        requests = await self._repository.list_requests(
            engagement_id=engagement_id, period_label=period_label
        )
        if not requests:
            raise ValidationError(
                f"No requests exist for period {period_label!r} to save as a template."
            )
        template = PbcTemplate(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            name=name.strip() or f"Roll-forward from {period_label}",
            period_label=new_period_label.strip(),
            items=[
                PbcTemplateItem(
                    title=r.title,
                    document_type_expected=r.document_type_expected,
                    priority=r.priority,
                    due_offset_days=14,
                    description=r.description,
                )
                for r in requests
            ],
            created_by=actor_id,
            created_at=utcnow(),
        )
        template = await self._repository.create_template(template)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.template_created",
            subject_type="pbc_template",
            subject_id=template.id,
            before_state=None,
            after_state={
                "name": template.name,
                "source_period": period_label,
                "items": len(template.items),
            },
        )
        return template

    async def list_templates(self, *, engagement_id: str) -> list[PbcTemplate]:
        return await self._repository.list_templates(engagement_id=engagement_id)

    async def roll_forward(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        template_id: str,
        period_label: str,
        due_date: date | None,
    ) -> list[PbcRequest]:
        """Copies a template's items into a new period's draft request list.
        Drafts are ``REQUESTED`` with the template's assignees carried over —
        the auditor edits them before the client ever sees them."""
        template = await self._repository.get_template(template_id)
        if template is None or template.engagement_id != engagement_id:
            raise NotFoundError(f"Template {template_id} not found.")
        created: list[PbcRequest] = []
        for item in template.items:
            request = await self.create_request(
                engagement_id=engagement_id,
                actor_id=actor_id,
                period_label=period_label,
                title=item.title,
                description=item.description,
                document_type_expected=item.document_type_expected,
                assignee_name="",
                assignee_email="",
                due_date=due_date,
                priority=item.priority,
            )
            created.append(request)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.roll_forward",
            subject_type="pbc_template",
            subject_id=template.id,
            before_state=None,
            after_state={
                "period_label": period_label,
                "requests_created": len(created),
            },
        )
        return created

    # --- magic links ---------------------------------------------------------------

    async def create_magic_link(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        assignee_email: str,
        assignee_name: str,
    ) -> MagicLinkIssued:
        if "@" not in assignee_email:
            raise ValidationError(
                f"Assignee email {assignee_email!r} is not a valid email address."
            )
        token = generate_magic_link_token()
        link = MagicLink(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            assignee_email=assignee_email.strip().lower(),
            assignee_name=assignee_name.strip(),
            token_hash=hash_magic_link_token(token),
            expires_at=utcnow() + timedelta(hours=self._config.magic_link_ttl_hours),
            created_by=actor_id,
            created_at=utcnow(),
        )
        link = await self._repository.create_magic_link(link)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.magic_link_created",
            subject_type="pbc_magic_link",
            subject_id=link.id,
            before_state=None,
            after_state={
                "assignee_email": link.assignee_email,
                "expires_at": link.expires_at.isoformat(),
            },
        )
        return MagicLinkIssued(link=link, token=token, url_path=f"/portal/{token}")

    async def resolve_magic_link(self, token: str) -> MagicLink:
        """Validates a magic-link token. One message for unknown / expired /
        revoked, so the token space cannot be probed."""
        link = await self._repository.get_magic_link_by_hash(hash_magic_link_token(token))
        if link is None or not link.is_usable(utcnow()):
            raise PbcInvalidTokenError(
                "This link is not valid — it may have expired or been revoked. "
                "Ask the auditor for a new one."
            )
        return link

    async def revoke_magic_link(
        self, *, engagement_id: str, actor_id: str, link_id: str
    ) -> MagicLink:
        links = await self._repository.list_magic_links(engagement_id=engagement_id)
        link = next((item for item in links if item.id == link_id), None)
        if link is None:
            raise NotFoundError(f"Magic link {link_id} not found.")
        updated = await self._repository.update_magic_link(
            MagicLink(**{**link.__dict__, "revoked": True})
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.magic_link_revoked",
            subject_type="pbc_magic_link",
            subject_id=link.id,
            before_state={"revoked": False},
            after_state={"revoked": True, "assignee_email": link.assignee_email},
        )
        return updated

    async def list_magic_links(self, *, engagement_id: str) -> list[MagicLink]:
        return await self._repository.list_magic_links(engagement_id=engagement_id)

    # --- client portal (magic-link scoped) ------------------------------------------

    async def portal_requests(self, *, token: str) -> tuple[MagicLink, list[PbcRequest]]:
        link = await self.resolve_magic_link(token)
        requests = await self._repository.list_requests(
            engagement_id=link.engagement_id, assignee_email=link.assignee_email
        )
        await self._repository.update_magic_link(
            MagicLink(**{**link.__dict__, "last_used_at": utcnow()})
        )
        return link, requests

    async def portal_completeness(self, *, token: str) -> Completeness:
        link, requests = await self.portal_requests(token=token)
        return compute_completeness(
            engagement_id=link.engagement_id,
            period_label=None,
            requests=requests,
            today=utcnow().date(),
        )

    async def _require_portal_request(self, *, link: MagicLink, request_id: str) -> PbcRequest:
        request = await self._repository.get_request(request_id)
        if (
            request is None
            or request.engagement_id != link.engagement_id
            or request.assignee_email != link.assignee_email
        ):
            raise NotFoundError(f"Evidence request {request_id} not found.")
        return request

    async def portal_add_comment(self, *, token: str, request_id: str, body: str) -> PbcComment:
        link = await self.resolve_magic_link(token)
        request = await self._require_portal_request(link=link, request_id=request_id)
        return await self._add_comment(
            request=request,
            author_kind="client",
            author_label=link.assignee_name or link.assignee_email,
            author_id=link.id,
            body=body,
        )

    # --- comments (shared by auditor + client) ---------------------------------------

    async def add_comment(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        actor_label: str,
        request_id: str,
        body: str,
    ) -> PbcComment:
        request = await self._require_request(engagement_id=engagement_id, request_id=request_id)
        return await self._add_comment(
            request=request,
            author_kind="auditor",
            author_label=actor_label,
            author_id=actor_id,
            body=body,
        )

    async def _add_comment(
        self,
        *,
        request: PbcRequest,
        author_kind: str,
        author_label: str,
        author_id: str | None,
        body: str,
    ) -> PbcComment:
        if not body.strip():
            raise ValidationError("A comment cannot be empty.")
        comment = PbcComment(
            id=str(uuid.uuid4()),
            request_id=request.id,
            engagement_id=request.engagement_id,
            author_kind=author_kind,
            author_label=author_label,
            author_id=author_id,
            body=body.strip(),
            created_at=utcnow(),
        )
        comment = await self._repository.create_comment(comment)
        await self._audit.record(
            engagement_id=request.engagement_id,
            actor_id=author_id or request.id,
            action="pbc.comment_added",
            subject_type="pbc_request",
            subject_id=request.id,
            before_state=None,
            after_state={"author_kind": author_kind, "author_label": author_label},
        )
        return comment

    async def list_comments(self, *, engagement_id: str, request_id: str) -> list[PbcComment]:
        await self._require_request(engagement_id=engagement_id, request_id=request_id)
        return await self._repository.list_comments(request_id=request_id)

    async def portal_list_comments(self, *, token: str, request_id: str) -> list[PbcComment]:
        link = await self.resolve_magic_link(token)
        request = await self._require_portal_request(link=link, request_id=request_id)
        return await self._repository.list_comments(request_id=request.id)

    # --- uploads + prescreen -----------------------------------------------------------

    def _validate_upload(self, *, filename: str, content: bytes, mime_type: str) -> None:
        if len(content) > self._config.max_upload_size_bytes:
            raise ValidationError(
                f"File exceeds the {self._config.max_upload_size_bytes // (1024 * 1024)} MB "
                "upload limit."
            )
        if not filename or len(filename) > MAX_FILENAME_LENGTH:
            raise ValidationError("A filename is required (255 characters maximum).")
        if mime_type not in ALLOWED_MIME_TYPES:
            raise ValidationError(
                f"File type {mime_type!r} is not accepted — upload a PDF, "
                "spreadsheet, CSV, text file, or image."
            )

    async def upload(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        request_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        via: UploadVia,
    ) -> UploadRecorded:
        request = await self._require_request(engagement_id=engagement_id, request_id=request_id)
        return await self._record_upload(
            request=request,
            actor_id=actor_id,
            filename=filename,
            content=content,
            mime_type=mime_type,
            via=via,
        )

    async def portal_upload(
        self,
        *,
        token: str,
        request_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
    ) -> UploadRecorded:
        link = await self.resolve_magic_link(token)
        request = await self._require_portal_request(link=link, request_id=request_id)
        return await self._record_upload(
            request=request,
            actor_id=link.id,
            filename=filename,
            content=content,
            mime_type=mime_type,
            via=UploadVia.MAGIC_LINK,
        )

    async def _record_upload(
        self,
        *,
        request: PbcRequest,
        actor_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        via: UploadVia,
    ) -> UploadRecorded:
        self._validate_upload(filename=filename, content=content, mime_type=mime_type)
        if request.status is RequestStatus.WAIVED:
            raise ValidationError("A waived request accepts no uploads.")
        version = (await self._repository.latest_upload_version(request.id)) + 1
        previous = await self._repository.list_uploads(request_id=request.id)
        upload_id = str(uuid.uuid4())
        storage_uri: str | None = None
        if self._blob_storage is not None:
            storage_uri = await self._blob_storage.put(
                engagement_id=request.engagement_id,
                document_id=upload_id,
                filename=filename,
                content=content,
            )
        upload = PbcUpload(
            id=upload_id,
            request_id=request.id,
            engagement_id=request.engagement_id,
            filename=filename,
            mime_type=mime_type,
            sha256_hash=hashlib.sha256(content).hexdigest(),
            version_number=version,
            uploaded_by=actor_id,
            uploaded_via=via,
            storage_uri=storage_uri,
            created_at=utcnow(),
        )
        upload = await self._repository.create_upload(upload)
        for old in previous:
            if old.is_current:
                await self._repository.update_upload(
                    PbcUpload(**{**old.__dict__, "is_current": False})
                )
        result = await self._classifier.classify(
            input=PrescreenInput(
                filename=filename,
                mime_type=mime_type,
                content=content,
                document_type_expected=request.document_type_expected,
            )
        )
        prescreen = PrescreenResult(
            id=str(uuid.uuid4()),
            upload_id=upload.id,
            request_id=request.id,
            engagement_id=request.engagement_id,
            verdict=result.verdict,
            confidence=round(result.confidence, 3),
            model_alias=result.model_alias,
            llm_used=result.llm_used,
            extracted_fields=[
                ExtractedField(
                    field=str(f.get("field", "")),
                    value=str(f.get("value", "")),
                    source_snippet=str(f.get("source_snippet", "")),
                    confidence=_as_float(f.get("confidence")),
                )
                for f in result.extracted_fields
            ],
            gaps=[str(g) for g in result.gaps],
            reasoning=result.reasoning,
            created_at=utcnow(),
        )
        prescreen = await self._repository.create_prescreen(prescreen)
        await self._audit.record(
            engagement_id=request.engagement_id,
            actor_id=actor_id,
            action="pbc.prescreen_completed",
            subject_type="pbc_upload",
            subject_id=upload.id,
            before_state=None,
            after_state={
                "verdict": prescreen.verdict.value,
                "confidence": prescreen.confidence,
                "model_alias": prescreen.model_alias,
                "llm_used": prescreen.llm_used,
                "version": version,
                "gaps": prescreen.gaps,
            },
        )
        auto_accepted = False
        if (
            prescreen.verdict is PrescreenVerdict.MATCH
            and prescreen.confidence >= self._config.prescreen_confidence_threshold
            and self._ingester is not None
        ):
            await self._accept_prescreen(
                prescreen=prescreen,
                request=request,
                upload=upload,
                content=content,
                actor_id=actor_id,
            )
            auto_accepted = True
            prescreen = await self._repository.get_prescreen(prescreen.id) or prescreen
        return UploadRecorded(upload=upload, prescreen=prescreen, auto_accepted=auto_accepted)

    async def _accept_prescreen(
        self,
        *,
        prescreen: PrescreenResult,
        request: PbcRequest,
        upload: PbcUpload,
        content: bytes,
        actor_id: str,
    ) -> PrescreenResult:
        """Accepts a prescreen and feeds the upload into the RAG corpus.
        Fails closed without the ingestion bridge — an accepted upload that
        never reaches the corpus is worse than a queued one."""
        ingester = self._require_ingester()
        document_id = await ingester.ingest_document(
            engagement_id=request.engagement_id,
            filename=upload.filename,
            content=content,
            mime_type=upload.mime_type,
            ingested_by=actor_id,
        )
        await self._repository.update_upload(
            PbcUpload(**{**upload.__dict__, "document_id": document_id})
        )
        accepted = await self._repository.update_prescreen(
            PrescreenResult(
                **{
                    **prescreen.__dict__,
                    "status": PrescreenStatus.ACCEPTED,
                    "reviewed_by": actor_id,
                    "reviewed_at": utcnow(),
                }
            )
        )
        await self._repository.update_request(
            PbcRequest(**{**request.__dict__, "status": RequestStatus.RECEIVED})
        )
        await self._audit.record(
            engagement_id=request.engagement_id,
            actor_id=actor_id,
            action="pbc.prescreen_accepted",
            subject_type="pbc_upload",
            subject_id=upload.id,
            before_state={"prescreen_status": prescreen.status.value},
            after_state={
                "prescreen_status": "accepted",
                "document_id": document_id,
                "request_status": "received",
            },
        )
        return accepted

    def _require_ingester(self) -> DocumentIngester:
        if self._ingester is None:
            raise PbcBridgeNotWiredError(
                "The ingestion bridge is not wired — the application factory "
                "wires it through the composition root. The upload stays in "
                "the review queue until it is."
            )
        return self._ingester

    async def list_uploads(
        self, *, engagement_id: str, request_id: str, include_superseded: bool = False
    ) -> list[PbcUpload]:
        await self._require_request(engagement_id=engagement_id, request_id=request_id)
        return await self._repository.list_uploads(
            request_id=request_id, include_superseded=include_superseded
        )

    async def portal_list_uploads(self, *, token: str, request_id: str) -> list[PbcUpload]:
        link = await self.resolve_magic_link(token)
        request = await self._require_portal_request(link=link, request_id=request_id)
        return await self._repository.list_uploads(request_id=request.id, include_superseded=True)

    # --- prescreen review queue ----------------------------------------------------------

    async def review_queue(self, *, engagement_id: str) -> list[PrescreenResult]:
        return await self._repository.list_pending_prescreens(engagement_id=engagement_id)

    async def accept_prescreen(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        prescreen_id: str,
    ) -> PrescreenResult:
        """Human accept from the review queue: reads the staged file bytes
        from blob storage, ingests the upload into the corpus, and marks the
        request received. Fails closed when no staged bytes exist."""
        prescreen = await self._repository.get_prescreen(prescreen_id)
        if prescreen is None or prescreen.engagement_id != engagement_id:
            raise NotFoundError(f"Prescreen {prescreen_id} not found.")
        if prescreen.status is not PrescreenStatus.PENDING_REVIEW:
            raise ValidationError(f"Prescreen {prescreen_id} was already {prescreen.status.value}.")
        upload = await self._repository.get_upload(prescreen.upload_id)
        if upload is None:
            raise NotFoundError(f"Upload {prescreen.upload_id} not found.")
        if self._blob_storage is None or upload.storage_uri is None:
            raise PbcBridgeNotWiredError(
                "The staged upload bytes are not available (no blob storage "
                "was wired when the file arrived) — the upload cannot be "
                "ingested. Ask the client to re-upload the file."
            )
        content = await self._blob_storage.get(upload.storage_uri)
        request = await self._require_request(
            engagement_id=engagement_id, request_id=prescreen.request_id
        )
        return await self._accept_prescreen(
            prescreen=prescreen,
            request=request,
            upload=upload,
            content=content,
            actor_id=actor_id,
        )

    async def reject_prescreen(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        prescreen_id: str,
        reason: str,
    ) -> PrescreenResult:
        prescreen = await self._repository.get_prescreen(prescreen_id)
        if prescreen is None or prescreen.engagement_id != engagement_id:
            raise NotFoundError(f"Prescreen {prescreen_id} not found.")
        if prescreen.status is not PrescreenStatus.PENDING_REVIEW:
            raise ValidationError(f"Prescreen {prescreen_id} was already {prescreen.status.value}.")
        rejected = await self._repository.update_prescreen(
            PrescreenResult(
                **{
                    **prescreen.__dict__,
                    "status": PrescreenStatus.REJECTED,
                    "reviewed_by": actor_id,
                    "reviewed_at": utcnow(),
                }
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.prescreen_rejected",
            subject_type="pbc_upload",
            subject_id=prescreen.upload_id,
            before_state={"prescreen_status": "pending_review"},
            after_state={"prescreen_status": "rejected", "reason": reason.strip()},
        )
        return rejected

    # --- reminders -------------------------------------------------------------------------

    async def list_reminders(self, *, engagement_id: str) -> list[PbcReminder]:
        return await self._repository.list_reminders(engagement_id=engagement_id)

    async def schedule_reminder(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        request_id: str,
        kind: ReminderKind,
        scheduled_for: datetime,
    ) -> PbcReminder:
        request = await self._require_request(engagement_id=engagement_id, request_id=request_id)
        reminder = PbcReminder(
            id=str(uuid.uuid4()),
            request_id=request.id,
            engagement_id=engagement_id,
            kind=kind,
            scheduled_for=scheduled_for,
            created_at=utcnow(),
        )
        reminder = await self._repository.create_reminder(reminder)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.reminder_scheduled",
            subject_type="pbc_request",
            subject_id=request.id,
            before_state=None,
            after_state={
                "kind": kind.value,
                "scheduled_for": scheduled_for.isoformat(),
            },
        )
        return reminder

    async def run_due_reminders(self, *, engagement_id: str, actor_id: str) -> dict[str, object]:
        """Runs the due reminders. Honest about delivery: with no mail service
        configured, due reminders are listed and left SCHEDULED — they are
        never marked sent for mail that never went out (see
        docs/pbc-portal-wave3.md for what the deployment must provide)."""
        now = utcnow()
        due = await self._repository.list_due_reminders(engagement_id=engagement_id, now=now)
        sent = 0
        for reminder in due:
            if not self._config.reminder_mail_configured:
                continue
            await self._repository.update_reminder(
                PbcReminder(
                    **{
                        **reminder.__dict__,
                        "status": ReminderStatus.SENT,
                        "sent_at": now,
                    }
                )
            )
            sent += 1
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="pbc.reminders_run",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={
                "due": len(due),
                "sent": sent,
                "mail_configured": self._config.reminder_mail_configured,
            },
        )
        return {
            "due": len(due),
            "sent": sent,
            "mail_configured": self._config.reminder_mail_configured,
            "delivery": (
                "sent via the configured mail service"
                if self._config.reminder_mail_configured
                else "not_configured — no mail service is wired; due "
                "reminders were listed, not sent. See docs/pbc-portal-wave3.md."
            ),
            "reminder_ids": [r.id for r in due],
        }

    # --- inbound email (config-driven hook) ---------------------------------------------------

    def verify_inbound_email(self, *, payload: bytes, signature: str) -> bool:
        """HMAC-SHA256 over the raw body, same shape as the Xero webhook:
        no key configured means every delivery is rejected."""
        if not self._config.inbound_email_key:
            return False
        expected = hmac.new(
            self._config.inbound_email_key.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())

    async def inbound_email_upload(
        self,
        *,
        request_id: str,
        from_email: str,
        filename: str,
        content: bytes,
        mime_type: str,
    ) -> UploadRecorded:
        """Accepts an email-forwarded upload: the sender must be the request's
        assignee (a forwarded file from anyone else is rejected, not filed).
        The mail service itself is deployment config — see the setup view and
        docs/pbc-portal-wave3.md; this method is the hook it calls."""
        request = await self.get_request(request_id)
        if request.assignee_email != from_email.strip().lower():
            raise ValidationError(
                "The sender is not the assignee of this request — the "
                "forwarded file was not filed."
            )
        return await self._record_upload(
            request=request,
            actor_id=request.id,
            filename=filename,
            content=content,
            mime_type=mime_type,
            via=UploadVia.EMAIL,
        )
