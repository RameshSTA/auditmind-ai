"""Postgres repository for the PBC context — the only module here that
knows SQLAlchemy. IDs are UUIDs in the database and strings in the domain,
so every boundary converts explicitly (``_uuid`` / ``_str``) rather than
relying on the driver to coerce.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.pbc.domain.entities import (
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
)
from auditmind_api.pbc.infrastructure.models import (
    MagicLinkModel,
    PbcCommentModel,
    PbcReminderModel,
    PbcRequestModel,
    PbcTemplateModel,
    PbcUploadModel,
    PrescreenModel,
)


def _uuid(value: str | UUID | None) -> UUID | None:
    if value is None:
        return None
    return value if isinstance(value, UUID) else UUID(str(value))


def _as_float(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _as_int(value: object, default: int = 0) -> int:
    return int(value) if isinstance(value, int | float) else default


def _str(value: UUID | str | None) -> str | None:
    return str(value) if value is not None else None


def _request_to_model(request: PbcRequest) -> PbcRequestModel:
    return PbcRequestModel(
        id=_uuid(request.id),
        engagement_id=_uuid(request.engagement_id),
        period_label=request.period_label,
        title=request.title,
        description=request.description,
        document_type_expected=request.document_type_expected,
        assignee_name=request.assignee_name,
        assignee_email=request.assignee_email,
        due_date=request.due_date,
        status=request.status.value,
        priority=request.priority.value,
        created_by=_uuid(request.created_by),
        waived_reason=request.waived_reason,
    )


def _model_to_request(row: PbcRequestModel) -> PbcRequest:
    return PbcRequest(
        id=str(row.id),
        engagement_id=str(row.engagement_id),
        period_label=row.period_label,
        title=row.title,
        description=row.description,
        document_type_expected=row.document_type_expected,
        assignee_name=row.assignee_name,
        assignee_email=row.assignee_email,
        due_date=row.due_date,
        status=RequestStatus(row.status),
        priority=RequestPriority(row.priority),
        created_by=_str(row.created_by),
        waived_reason=row.waived_reason,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _upload_to_model(upload: PbcUpload) -> PbcUploadModel:
    return PbcUploadModel(
        id=_uuid(upload.id),
        request_id=_uuid(upload.request_id),
        engagement_id=_uuid(upload.engagement_id),
        filename=upload.filename,
        mime_type=upload.mime_type,
        sha256_hash=upload.sha256_hash,
        version_number=upload.version_number,
        uploaded_by=_uuid(upload.uploaded_by),
        uploaded_via=upload.uploaded_via.value,
        document_id=_uuid(upload.document_id),
        storage_uri=upload.storage_uri,
        is_current=upload.is_current,
    )


def _model_to_upload(row: PbcUploadModel) -> PbcUpload:
    return PbcUpload(
        id=str(row.id),
        request_id=str(row.request_id),
        engagement_id=str(row.engagement_id),
        filename=row.filename,
        mime_type=row.mime_type,
        sha256_hash=row.sha256_hash,
        version_number=row.version_number,
        uploaded_by=_str(row.uploaded_by),
        uploaded_via=UploadVia(row.uploaded_via),
        document_id=_str(row.document_id),
        storage_uri=row.storage_uri,
        is_current=row.is_current,
        created_at=row.created_at,
    )


def _prescreen_to_model(prescreen: PrescreenResult) -> PrescreenModel:
    return PrescreenModel(
        id=_uuid(prescreen.id),
        upload_id=_uuid(prescreen.upload_id),
        request_id=_uuid(prescreen.request_id),
        engagement_id=_uuid(prescreen.engagement_id),
        verdict=prescreen.verdict.value,
        confidence=prescreen.confidence,
        model_alias=prescreen.model_alias,
        llm_used=prescreen.llm_used,
        extracted_fields=[
            {
                "field": f.field,
                "value": f.value,
                "source_snippet": f.source_snippet,
                "confidence": f.confidence,
            }
            for f in prescreen.extracted_fields
        ],
        gaps=list(prescreen.gaps),
        reasoning=prescreen.reasoning,
        status=prescreen.status.value,
        reviewed_by=_uuid(prescreen.reviewed_by),
        reviewed_at=prescreen.reviewed_at,
    )


def _model_to_prescreen(row: PrescreenModel) -> PrescreenResult:
    return PrescreenResult(
        id=str(row.id),
        upload_id=str(row.upload_id),
        request_id=str(row.request_id),
        engagement_id=str(row.engagement_id),
        verdict=PrescreenVerdict(row.verdict),
        confidence=row.confidence,
        model_alias=row.model_alias,
        llm_used=row.llm_used,
        extracted_fields=[
            ExtractedField(
                field=str(f.get("field", "")),
                value=str(f.get("value", "")),
                source_snippet=str(f.get("source_snippet", "")),
                confidence=_as_float(f.get("confidence")),
            )
            for f in (row.extracted_fields or [])
        ],
        gaps=list(row.gaps or []),
        reasoning=row.reasoning,
        status=PrescreenStatus(row.status),
        reviewed_by=_str(row.reviewed_by),
        reviewed_at=row.reviewed_at,
        created_at=row.created_at,
    )


class PostgresPbcRepository:
    """SQLAlchemy implementation of the PBC repository port."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- requests ------------------------------------------------------------

    async def create_request(self, request: PbcRequest) -> PbcRequest:
        model = _request_to_model(request)
        self._session.add(model)
        await self._session.flush()
        return _model_to_request(model)

    async def get_request(self, request_id: str) -> PbcRequest | None:
        row = await self._session.get(PbcRequestModel, _uuid(request_id))
        return _model_to_request(row) if row is not None else None

    async def list_requests(
        self,
        *,
        engagement_id: str,
        period_label: str | None = None,
        assignee_email: str | None = None,
    ) -> list[PbcRequest]:
        stmt = select(PbcRequestModel).where(PbcRequestModel.engagement_id == _uuid(engagement_id))
        if period_label is not None:
            stmt = stmt.where(PbcRequestModel.period_label == period_label)
        if assignee_email is not None:
            stmt = stmt.where(PbcRequestModel.assignee_email == assignee_email)
        stmt = stmt.order_by(PbcRequestModel.created_at)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_model_to_request(row) for row in rows]

    async def update_request(self, request: PbcRequest) -> PbcRequest:
        model = await self._session.get(PbcRequestModel, _uuid(request.id))
        if model is None:
            raise ValueError(f"PBC request {request.id} not found.")
        for key, value in {
            "status": request.status.value,
            "priority": request.priority.value,
            "title": request.title,
            "description": request.description,
            "document_type_expected": request.document_type_expected,
            "assignee_name": request.assignee_name,
            "assignee_email": request.assignee_email,
            "due_date": request.due_date,
            "waived_reason": request.waived_reason,
        }.items():
            setattr(model, key, value)
        await self._session.flush()
        return _model_to_request(model)

    # --- uploads ---------------------------------------------------------------

    async def create_upload(self, upload: PbcUpload) -> PbcUpload:
        model = _upload_to_model(upload)
        self._session.add(model)
        await self._session.flush()
        return _model_to_upload(model)

    async def get_upload(self, upload_id: str) -> PbcUpload | None:
        row = await self._session.get(PbcUploadModel, _uuid(upload_id))
        return _model_to_upload(row) if row is not None else None

    async def list_uploads(
        self, *, request_id: str, include_superseded: bool = False
    ) -> list[PbcUpload]:
        stmt = select(PbcUploadModel).where(PbcUploadModel.request_id == _uuid(request_id))
        if not include_superseded:
            stmt = stmt.where(PbcUploadModel.is_current.is_(True))
        stmt = stmt.order_by(PbcUploadModel.version_number)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_model_to_upload(row) for row in rows]

    async def update_upload(self, upload: PbcUpload) -> PbcUpload:
        model = await self._session.get(PbcUploadModel, _uuid(upload.id))
        if model is None:
            raise ValueError(f"PBC upload {upload.id} not found.")
        model.document_id = _uuid(upload.document_id)
        model.is_current = upload.is_current
        await self._session.flush()
        return _model_to_upload(model)

    async def latest_upload_version(self, request_id: str) -> int:
        stmt = select(func.max(PbcUploadModel.version_number)).where(
            PbcUploadModel.request_id == _uuid(request_id)
        )
        value = (await self._session.execute(stmt)).scalar_one_or_none()
        return int(value) if value is not None else 0

    # --- prescreens --------------------------------------------------------------

    async def create_prescreen(self, prescreen: PrescreenResult) -> PrescreenResult:
        model = _prescreen_to_model(prescreen)
        self._session.add(model)
        await self._session.flush()
        return _model_to_prescreen(model)

    async def get_prescreen(self, prescreen_id: str) -> PrescreenResult | None:
        row = await self._session.get(PrescreenModel, _uuid(prescreen_id))
        return _model_to_prescreen(row) if row is not None else None

    async def get_prescreen_for_upload(self, upload_id: str) -> PrescreenResult | None:
        stmt = (
            select(PrescreenModel)
            .where(PrescreenModel.upload_id == _uuid(upload_id))
            .order_by(PrescreenModel.created_at.desc())
        )
        row = (await self._session.execute(stmt)).scalars().first()
        return _model_to_prescreen(row) if row is not None else None

    async def list_pending_prescreens(self, *, engagement_id: str) -> list[PrescreenResult]:
        stmt = (
            select(PrescreenModel)
            .where(PrescreenModel.engagement_id == _uuid(engagement_id))
            .where(PrescreenModel.status == PrescreenStatus.PENDING_REVIEW.value)
            .order_by(PrescreenModel.created_at)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_model_to_prescreen(row) for row in rows]

    async def update_prescreen(self, prescreen: PrescreenResult) -> PrescreenResult:
        model = await self._session.get(PrescreenModel, _uuid(prescreen.id))
        if model is None:
            raise ValueError(f"Prescreen {prescreen.id} not found.")
        model.status = prescreen.status.value
        model.reviewed_by = _uuid(prescreen.reviewed_by)
        model.reviewed_at = prescreen.reviewed_at
        await self._session.flush()
        return _model_to_prescreen(model)

    # --- comments -----------------------------------------------------------------

    async def create_comment(self, comment: PbcComment) -> PbcComment:
        model = PbcCommentModel(
            id=_uuid(comment.id),
            request_id=_uuid(comment.request_id),
            engagement_id=_uuid(comment.engagement_id),
            author_kind=comment.author_kind,
            author_label=comment.author_label,
            author_id=_uuid(comment.author_id),
            body=comment.body,
        )
        self._session.add(model)
        await self._session.flush()
        return PbcComment(
            id=str(model.id),
            request_id=str(model.request_id),
            engagement_id=str(model.engagement_id),
            author_kind=model.author_kind,
            author_label=model.author_label,
            author_id=_str(model.author_id),
            body=model.body,
            created_at=model.created_at,
        )

    async def list_comments(self, *, request_id: str) -> list[PbcComment]:
        stmt = (
            select(PbcCommentModel)
            .where(PbcCommentModel.request_id == _uuid(request_id))
            .order_by(PbcCommentModel.created_at)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            PbcComment(
                id=str(row.id),
                request_id=str(row.request_id),
                engagement_id=str(row.engagement_id),
                author_kind=row.author_kind,
                author_label=row.author_label,
                author_id=_str(row.author_id),
                body=row.body,
                created_at=row.created_at,
            )
            for row in rows
        ]

    # --- reminders ------------------------------------------------------------------

    async def create_reminder(self, reminder: PbcReminder) -> PbcReminder:
        model = PbcReminderModel(
            id=_uuid(reminder.id),
            request_id=_uuid(reminder.request_id),
            engagement_id=_uuid(reminder.engagement_id),
            kind=reminder.kind.value,
            scheduled_for=reminder.scheduled_for,
            status=reminder.status.value,
        )
        self._session.add(model)
        await self._session.flush()
        return PbcReminder(
            id=str(model.id),
            request_id=str(model.request_id),
            engagement_id=str(model.engagement_id),
            kind=ReminderKind(model.kind),
            scheduled_for=model.scheduled_for,
            status=ReminderStatus(model.status),
            sent_at=model.sent_at,
            created_at=model.created_at,
        )

    async def list_reminders(self, *, engagement_id: str) -> list[PbcReminder]:
        stmt = (
            select(PbcReminderModel)
            .where(PbcReminderModel.engagement_id == _uuid(engagement_id))
            .order_by(PbcReminderModel.scheduled_for)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._row_to_reminder(row) for row in rows]

    async def list_due_reminders(self, *, engagement_id: str, now: datetime) -> list[PbcReminder]:
        stmt = (
            select(PbcReminderModel)
            .where(PbcReminderModel.engagement_id == _uuid(engagement_id))
            .where(PbcReminderModel.status == ReminderStatus.SCHEDULED.value)
            .where(PbcReminderModel.scheduled_for <= now)
            .order_by(PbcReminderModel.scheduled_for)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._row_to_reminder(row) for row in rows]

    async def update_reminder(self, reminder: PbcReminder) -> PbcReminder:
        model = await self._session.get(PbcReminderModel, _uuid(reminder.id))
        if model is None:
            raise ValueError(f"PBC reminder {reminder.id} not found.")
        model.status = reminder.status.value
        model.sent_at = reminder.sent_at
        await self._session.flush()
        return self._row_to_reminder(model)

    @staticmethod
    def _row_to_reminder(row: PbcReminderModel) -> PbcReminder:
        return PbcReminder(
            id=str(row.id),
            request_id=str(row.request_id),
            engagement_id=str(row.engagement_id),
            kind=ReminderKind(row.kind),
            scheduled_for=row.scheduled_for,
            status=ReminderStatus(row.status),
            sent_at=row.sent_at,
            created_at=row.created_at,
        )

    # --- magic links ------------------------------------------------------------------

    async def create_magic_link(self, link: MagicLink) -> MagicLink:
        model = MagicLinkModel(
            id=_uuid(link.id),
            engagement_id=_uuid(link.engagement_id),
            assignee_email=link.assignee_email,
            assignee_name=link.assignee_name,
            token_hash=link.token_hash,
            expires_at=link.expires_at,
            revoked=link.revoked,
            created_by=_uuid(link.created_by),
        )
        self._session.add(model)
        await self._session.flush()
        return self._row_to_magic_link(model)

    async def get_magic_link_by_hash(self, token_hash: str) -> MagicLink | None:
        stmt = select(MagicLinkModel).where(MagicLinkModel.token_hash == token_hash)
        row = (await self._session.execute(stmt)).scalars().first()
        return self._row_to_magic_link(row) if row is not None else None

    async def list_magic_links(self, *, engagement_id: str) -> list[MagicLink]:
        stmt = (
            select(MagicLinkModel)
            .where(MagicLinkModel.engagement_id == _uuid(engagement_id))
            .order_by(MagicLinkModel.created_at)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._row_to_magic_link(row) for row in rows]

    async def update_magic_link(self, link: MagicLink) -> MagicLink:
        model = await self._session.get(MagicLinkModel, _uuid(link.id))
        if model is None:
            raise ValueError(f"Magic link {link.id} not found.")
        model.revoked = link.revoked
        model.last_used_at = link.last_used_at
        await self._session.flush()
        return self._row_to_magic_link(model)

    @staticmethod
    def _row_to_magic_link(row: MagicLinkModel) -> MagicLink:
        return MagicLink(
            id=str(row.id),
            engagement_id=str(row.engagement_id),
            assignee_email=row.assignee_email,
            assignee_name=row.assignee_name,
            token_hash=row.token_hash,
            expires_at=row.expires_at,
            revoked=row.revoked,
            last_used_at=row.last_used_at,
            created_by=_str(row.created_by),
            created_at=row.created_at,
        )

    # --- templates ----------------------------------------------------------------------

    async def create_template(self, template: PbcTemplate) -> PbcTemplate:
        model = PbcTemplateModel(
            id=_uuid(template.id),
            engagement_id=_uuid(template.engagement_id),
            name=template.name,
            period_label=template.period_label,
            items=[
                {
                    "title": item.title,
                    "document_type_expected": item.document_type_expected,
                    "priority": item.priority.value,
                    "due_offset_days": item.due_offset_days,
                    "description": item.description,
                }
                for item in template.items
            ],
            created_by=_uuid(template.created_by),
        )
        self._session.add(model)
        await self._session.flush()
        return self._row_to_template(model)

    async def get_template(self, template_id: str) -> PbcTemplate | None:
        row = await self._session.get(PbcTemplateModel, _uuid(template_id))
        return self._row_to_template(row) if row is not None else None

    async def list_templates(self, *, engagement_id: str) -> list[PbcTemplate]:
        stmt = (
            select(PbcTemplateModel)
            .where(PbcTemplateModel.engagement_id == _uuid(engagement_id))
            .order_by(PbcTemplateModel.created_at)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._row_to_template(row) for row in rows]

    @staticmethod
    def _row_to_template(row: PbcTemplateModel) -> PbcTemplate:
        return PbcTemplate(
            id=str(row.id),
            engagement_id=str(row.engagement_id),
            name=row.name,
            period_label=row.period_label,
            items=[
                PbcTemplateItem(
                    title=str(item.get("title", "")),
                    document_type_expected=str(item.get("document_type_expected", "document")),
                    priority=RequestPriority(str(item.get("priority", "medium"))),
                    due_offset_days=_as_int(item.get("due_offset_days"), 14),
                    description=str(item.get("description", "")),
                )
                for item in (row.items or [])
            ],
            created_by=_str(row.created_by),
            created_at=row.created_at,
        )
