"""Service tests for the PBC context — the orchestrator against in-memory
fakes (repository, classifier, ingester, blob storage, audit recorder).
No HTTP, no database, no live LLM.
"""

from __future__ import annotations

import hashlib
import hmac as hmac_module
from datetime import UTC, date, datetime, timedelta

import pytest

from auditmind_api.pbc.application.services import (
    PbcConfig,
    PbcService,
)
from auditmind_api.pbc.domain.entities import (
    MagicLink,
    PbcComment,
    PbcReminder,
    PbcRequest,
    PbcTemplate,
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
from auditmind_api.pbc.domain.ports import (
    PrescreenClassifierResult,
    PrescreenInput,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError

ENGAGEMENT_ID = "eng-1"
ACTOR_ID = "11111111-1111-1111-1111-111111111111"
CLIENT_EMAIL = "client@example.com"
OTHER_EMAIL = "other@example.com"


class FakeAudit:
    def __init__(self) -> None:
        self.actions: list[str] = []

    async def record(self, **kwargs: object) -> None:
        self.actions.append(str(kwargs.get("action")))


class FakeClassifier:
    """Returns the canned result, or a match when the filename says so."""

    def __init__(self, result: PrescreenClassifierResult | None = None) -> None:
        self._result = result
        self.calls: list[PrescreenInput] = []

    async def classify(self, *, input: PrescreenInput) -> PrescreenClassifierResult:
        self.calls.append(input)
        if self._result is not None:
            return self._result
        return PrescreenClassifierResult(
            verdict=PrescreenVerdict.MATCH,
            confidence=0.9,
            model_alias="audit-cheap",
            llm_used=False,
            extracted_fields=[
                {
                    "field": "total_amount",
                    "value": "$1,000.00",
                    "source_snippet": "Total $1,000.00",
                    "confidence": 0.8,
                }
            ],
            gaps=[],
            reasoning="Heuristic match.",
        )


class FakeIngester:
    def __init__(self) -> None:
        self.ingested: list[dict[str, object]] = []

    async def ingest_document(
        self,
        *,
        engagement_id: str,
        filename: str,
        content: bytes,
        mime_type: str,
        ingested_by: str,
    ) -> str:
        self.ingested.append({"filename": filename, "content": content})
        return "doc-1"


class FakeBlob:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    async def put(
        self, *, engagement_id: str, document_id: str, filename: str, content: bytes
    ) -> str:
        uri = f"{engagement_id}/{document_id}"
        self.store[uri] = content
        return uri

    async def get(self, storage_uri: str) -> bytes:
        return self.store[storage_uri]


class FakeRepository:
    def __init__(self) -> None:
        self.requests: dict[str, PbcRequest] = {}
        self.uploads: dict[str, PbcUpload] = {}
        self.prescreens: dict[str, PrescreenResult] = {}
        self.comments: list[PbcComment] = []
        self.reminders: dict[str, PbcReminder] = {}
        self.magic_links: dict[str, MagicLink] = {}
        self.templates: dict[str, PbcTemplate] = {}

    async def create_request(self, request: PbcRequest) -> PbcRequest:
        self.requests[request.id] = request
        return request

    async def get_request(self, request_id: str) -> PbcRequest | None:
        return self.requests.get(request_id)

    async def list_requests(
        self,
        *,
        engagement_id: str,
        period_label: str | None = None,
        assignee_email: str | None = None,
    ) -> list[PbcRequest]:
        rows = [r for r in self.requests.values() if r.engagement_id == engagement_id]
        if period_label is not None:
            rows = [r for r in rows if r.period_label == period_label]
        if assignee_email is not None:
            rows = [r for r in rows if r.assignee_email == assignee_email]
        return rows

    async def update_request(self, request: PbcRequest) -> PbcRequest:
        self.requests[request.id] = request
        return request

    async def create_upload(self, upload: PbcUpload) -> PbcUpload:
        self.uploads[upload.id] = upload
        return upload

    async def get_upload(self, upload_id: str) -> PbcUpload | None:
        return self.uploads.get(upload_id)

    async def list_uploads(
        self, *, request_id: str, include_superseded: bool = False
    ) -> list[PbcUpload]:
        rows = [u for u in self.uploads.values() if u.request_id == request_id]
        if not include_superseded:
            rows = [u for u in rows if u.is_current]
        return sorted(rows, key=lambda u: u.version_number)

    async def update_upload(self, upload: PbcUpload) -> PbcUpload:
        self.uploads[upload.id] = upload
        return upload

    async def latest_upload_version(self, request_id: str) -> int:
        versions = [u.version_number for u in self.uploads.values() if u.request_id == request_id]
        return max(versions, default=0)

    async def create_prescreen(self, prescreen: PrescreenResult) -> PrescreenResult:
        self.prescreens[prescreen.id] = prescreen
        return prescreen

    async def get_prescreen(self, prescreen_id: str) -> PrescreenResult | None:
        return self.prescreens.get(prescreen_id)

    async def get_prescreen_for_upload(self, upload_id: str) -> PrescreenResult | None:
        rows = [p for p in self.prescreens.values() if p.upload_id == upload_id]
        return rows[-1] if rows else None

    async def list_pending_prescreens(self, *, engagement_id: str) -> list[PrescreenResult]:
        return [
            p
            for p in self.prescreens.values()
            if p.engagement_id == engagement_id and p.status is PrescreenStatus.PENDING_REVIEW
        ]

    async def update_prescreen(self, prescreen: PrescreenResult) -> PrescreenResult:
        self.prescreens[prescreen.id] = prescreen
        return prescreen

    async def create_comment(self, comment: PbcComment) -> PbcComment:
        self.comments.append(comment)
        return comment

    async def list_comments(self, *, request_id: str) -> list[PbcComment]:
        return [c for c in self.comments if c.request_id == request_id]

    async def create_reminder(self, reminder: PbcReminder) -> PbcReminder:
        self.reminders[reminder.id] = reminder
        return reminder

    async def list_reminders(self, *, engagement_id: str) -> list[PbcReminder]:
        return [r for r in self.reminders.values() if r.engagement_id == engagement_id]

    async def list_due_reminders(self, *, engagement_id: str, now: datetime) -> list[PbcReminder]:
        return [
            r
            for r in self.reminders.values()
            if r.engagement_id == engagement_id
            and r.status is ReminderStatus.SCHEDULED
            and r.scheduled_for <= now
        ]

    async def update_reminder(self, reminder: PbcReminder) -> PbcReminder:
        self.reminders[reminder.id] = reminder
        return reminder

    async def create_magic_link(self, link: MagicLink) -> MagicLink:
        self.magic_links[link.id] = link
        return link

    async def get_magic_link_by_hash(self, token_hash: str) -> MagicLink | None:
        return next(
            (link for link in self.magic_links.values() if link.token_hash == token_hash),
            None,
        )

    async def list_magic_links(self, *, engagement_id: str) -> list[MagicLink]:
        return [link for link in self.magic_links.values() if link.engagement_id == engagement_id]

    async def update_magic_link(self, link: MagicLink) -> MagicLink:
        self.magic_links[link.id] = link
        return link

    async def create_template(self, template: PbcTemplate) -> PbcTemplate:
        self.templates[template.id] = template
        return template

    async def get_template(self, template_id: str) -> PbcTemplate | None:
        return self.templates.get(template_id)

    async def list_templates(self, *, engagement_id: str) -> list[PbcTemplate]:
        return [t for t in self.templates.values() if t.engagement_id == engagement_id]


def _service(
    *,
    classifier: FakeClassifier | None = None,
    ingester: FakeIngester | None | str = "default",
    config: PbcConfig | None = None,
) -> tuple[PbcService, FakeRepository, FakeAudit, FakeIngester | None, FakeBlob]:
    repository = FakeRepository()
    audit = FakeAudit()
    blob = FakeBlob()
    resolved_ingester = FakeIngester() if ingester == "default" else ingester
    service = PbcService(
        repository=repository,
        classifier=classifier or FakeClassifier(),
        ingester=resolved_ingester,
        blob_storage=blob,
        audit_recorder=audit,
        config=config or PbcConfig(),
    )
    return service, repository, audit, resolved_ingester, blob


async def _make_request(
    service: PbcService, *, email: str = CLIENT_EMAIL, due: date | None = None
) -> PbcRequest:
    return await service.create_request(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        period_label="FY2026",
        title="Bank statements",
        description="June bank statements",
        document_type_expected="bank_statement",
        assignee_name="Client",
        assignee_email=email,
        due_date=due,
        priority=RequestPriority.HIGH,
    )


# --- requests -------------------------------------------------------------------


async def test_create_request_validates_email_and_schedules_a_reminder() -> None:
    service, repository, audit, _, _ = _service()
    with pytest.raises(ValidationError):
        await service.create_request(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            period_label="FY2026",
            title="X",
            description="",
            document_type_expected="bank_statement",
            assignee_name="C",
            assignee_email="not-an-email",
            due_date=None,
            priority=RequestPriority.LOW,
        )
    request = await _make_request(service, due=date(2026, 12, 20))
    assert request.status is RequestStatus.REQUESTED
    reminders = await repository.list_reminders(engagement_id=ENGAGEMENT_ID)
    assert len(reminders) == 1
    assert reminders[0].kind is ReminderKind.DUE_SOON
    assert reminders[0].scheduled_for.date() == date(2026, 12, 17)
    assert "pbc.request_created" in audit.actions


async def test_waive_received_request_is_refused() -> None:
    service, _, _, _, _ = _service()
    request = await _make_request(service)
    await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement total $1,000.00",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    with pytest.raises(ValidationError):
        await service.waive_request(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            request_id=request.id,
            reason="no longer needed",
        )


async def test_completeness_is_visible_for_the_engagement() -> None:
    service, _, _, _, _ = _service()
    first = await _make_request(service, due=date(2026, 11, 1))
    await _make_request(service, email=OTHER_EMAIL, due=date(2026, 12, 31))
    await service.waive_request(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=first.id,
        reason="superseded",
    )
    completeness = await service.completeness(engagement_id=ENGAGEMENT_ID)
    assert completeness.total == 2
    assert completeness.waived == 1
    assert completeness.outstanding == 1
    assert completeness.percent_complete == 50.0


# --- magic links + portal scoping ---------------------------------------------------


async def test_magic_link_resolves_and_scopes_to_its_own_items_only() -> None:
    service, _, _, _, _ = _service()
    mine = await _make_request(service)
    await _make_request(service, email=OTHER_EMAIL)
    issued = await service.create_magic_link(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        assignee_email=CLIENT_EMAIL,
        assignee_name="Client",
    )
    assert issued.token != issued.link.token_hash
    assert issued.url_path == f"/portal/{issued.token}"
    link, requests = await service.portal_requests(token=issued.token)
    assert link.assignee_email == CLIENT_EMAIL
    assert [r.id for r in requests] == [mine.id]
    # The other client's request is invisible, not an error to probe with.
    with pytest.raises(NotFoundError):
        await service.portal_list_comments(
            token=issued.token, request_id=(await _make_request(service, email=OTHER_EMAIL)).id
        )


async def test_magic_link_unknown_expired_or_revoked_is_one_401() -> None:
    from auditmind_api.pbc.application.exceptions import PbcInvalidTokenError

    service, repository, _, _, _ = _service()
    with pytest.raises(PbcInvalidTokenError):
        await service.resolve_magic_link("no-such-token")
    issued = await service.create_magic_link(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        assignee_email=CLIENT_EMAIL,
        assignee_name="Client",
    )
    await service.revoke_magic_link(
        engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, link_id=issued.link.id
    )
    with pytest.raises(PbcInvalidTokenError):
        await service.resolve_magic_link(issued.token)
    # Expired: rewrite the stored link's expiry in the fake.
    issued2 = await service.create_magic_link(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        assignee_email=CLIENT_EMAIL,
        assignee_name="Client",
    )
    stored = repository.magic_links[issued2.link.id]
    repository.magic_links[stored.id] = MagicLink(
        **{**stored.__dict__, "expires_at": datetime.now(UTC) - timedelta(hours=1)}
    )
    with pytest.raises(PbcInvalidTokenError):
        await service.resolve_magic_link(issued2.token)


# --- uploads + prescreen ---------------------------------------------------------------


async def test_confident_match_auto_accepts_and_feeds_the_rag_corpus() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    service, repository, audit, ingester, _ = _service()
    request = await _make_request(service)
    recorded = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement total $1,000.00",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    assert recorded.auto_accepted is True
    assert recorded.prescreen.status is PrescreenStatus.ACCEPTED
    assert recorded.prescreen.llm_used is False
    assert len(ingester.ingested) == 1
    assert ingester.ingested[0]["filename"] == "bank-statement.pdf"
    stored = await repository.get_request(request.id)
    assert stored is not None and stored.status is RequestStatus.RECEIVED
    upload = await repository.get_upload(recorded.upload.id)
    assert upload is not None and upload.document_id == "doc-1"
    assert "pbc.prescreen_completed" in audit.actions
    assert "pbc.prescreen_accepted" in audit.actions


async def test_without_ingester_a_confident_match_waits_in_the_review_queue() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    service, _, _, _, _ = _service(ingester=None)
    request = await _make_request(service)
    recorded = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement total $1,000.00",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    assert recorded.auto_accepted is False
    assert recorded.prescreen.status is PrescreenStatus.PENDING_REVIEW
    queue = await service.review_queue(engagement_id=ENGAGEMENT_ID)
    assert [p.id for p in queue] == [recorded.prescreen.id]


async def test_low_confidence_is_never_auto_accepted() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    low = PrescreenClassifierResult(
        verdict=PrescreenVerdict.MATCH,
        confidence=0.5,
        model_alias="audit-cheap",
        llm_used=False,
        extracted_fields=[],
        gaps=["uncertain"],
        reasoning="Low confidence.",
    )
    service, _, _, ingester, _ = _service(classifier=FakeClassifier(low))
    request = await _make_request(service)
    recorded = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    assert recorded.auto_accepted is False
    assert recorded.prescreen.status is PrescreenStatus.PENDING_REVIEW
    assert ingester.ingested == []


async def test_second_upload_supersedes_the_first_and_keeps_the_trail() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    service, _, _, _, _ = _service()
    request = await _make_request(service)
    first = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement v1",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    second = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement v2",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    assert first.upload.version_number == 1
    assert second.upload.version_number == 2
    all_versions = await service.list_uploads(
        engagement_id=ENGAGEMENT_ID, request_id=request.id, include_superseded=True
    )
    assert [u.version_number for u in all_versions] == [1, 2]
    assert [u.is_current for u in all_versions] == [False, True]
    current = await service.list_uploads(engagement_id=ENGAGEMENT_ID, request_id=request.id)
    assert [u.version_number for u in current] == [2]


async def test_human_accept_from_the_queue_ingests_the_staged_bytes() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    wrong = PrescreenClassifierResult(
        verdict=PrescreenVerdict.WRONG_DOCUMENT,
        confidence=0.8,
        model_alias="audit-cheap",
        llm_used=False,
        extracted_fields=[],
        gaps=["Not a bank statement."],
        reasoning="Wrong document.",
    )
    service, _, _, ingester, blob = _service(classifier=FakeClassifier(wrong))
    request = await _make_request(service)
    recorded = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="photo.pdf",
        content=b"not a statement",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    assert recorded.prescreen.status is PrescreenStatus.PENDING_REVIEW
    accepted = await service.accept_prescreen(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        prescreen_id=recorded.prescreen.id,
    )
    assert accepted.status is PrescreenStatus.ACCEPTED
    assert ingester.ingested[0]["content"] == b"not a statement"
    stored = await service.get_request(request.id)
    assert stored.status is RequestStatus.RECEIVED
    # A second accept is refused — the prescreen is no longer pending.
    with pytest.raises(ValidationError):
        await service.accept_prescreen(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            prescreen_id=recorded.prescreen.id,
        )


async def test_reject_keeps_the_request_open() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    service, _, _, _, _ = _service(ingester=None)
    request = await _make_request(service)
    recorded = await service.upload(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        request_id=request.id,
        filename="bank-statement.pdf",
        content=b"Bank Statement",
        mime_type="application/pdf",
        via=UploadVia.PORTAL,
    )
    rejected = await service.reject_prescreen(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        prescreen_id=recorded.prescreen.id,
        reason="Wrong period.",
    )
    assert rejected.status is PrescreenStatus.REJECTED
    stored = await service.get_request(request.id)
    assert stored.status is RequestStatus.REQUESTED


async def test_upload_rejects_oversize_and_wrong_type() -> None:
    from auditmind_api.pbc.domain.entities import UploadVia

    service, _, _, _, _ = _service(config=PbcConfig(max_upload_size_bytes=10))
    request = await _make_request(service)
    with pytest.raises(ValidationError):
        await service.upload(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            request_id=request.id,
            filename="big.pdf",
            content=b"0123456789ABCDEF",
            mime_type="application/pdf",
            via=UploadVia.PORTAL,
        )
    with pytest.raises(ValidationError):
        await service.upload(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            request_id=request.id,
            filename="run.exe",
            content=b"tiny",
            mime_type="application/x-msdownload",
            via=UploadVia.PORTAL,
        )


# --- comments ----------------------------------------------------------------------


async def test_comments_work_for_auditor_and_for_the_client() -> None:
    service, _, _, _, _ = _service()
    request = await _make_request(service)
    await service.add_comment(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        actor_label="Auditor",
        request_id=request.id,
        body="Please include the June closing balance.",
    )
    issued = await service.create_magic_link(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        assignee_email=CLIENT_EMAIL,
        assignee_name="Client",
    )
    await service.portal_add_comment(
        token=issued.token, request_id=request.id, body="Uploaded — see v2."
    )
    comments = await service.list_comments(engagement_id=ENGAGEMENT_ID, request_id=request.id)
    assert [c.author_kind for c in comments] == ["auditor", "client"]
    assert [c.body for c in comments] == [
        "Please include the June closing balance.",
        "Uploaded — see v2.",
    ]


# --- templates / roll-forward ----------------------------------------------------------


async def test_roll_forward_copies_last_period_as_drafts() -> None:
    service, _, _, _, _ = _service()
    await _make_request(service)
    template = await service.create_template_from_period(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        name="FY2026 template",
        period_label="FY2026",
        new_period_label="FY2027",
    )
    assert len(template.items) == 1
    drafts = await service.roll_forward(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        template_id=template.id,
        period_label="FY2027",
        due_date=date(2027, 6, 30),
    )
    assert len(drafts) == 1
    assert drafts[0].period_label == "FY2027"
    assert drafts[0].assignee_email == ""
    assert drafts[0].status is RequestStatus.REQUESTED
    with pytest.raises(ValidationError):
        await service.create_template_from_period(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            name="empty",
            period_label="FY2099",
            new_period_label="FY2100",
        )


# --- reminders ------------------------------------------------------------------------


async def test_run_due_reminders_never_marks_sent_without_mail() -> None:
    service, _, _, _, _ = _service()
    # Due 1 Dec → the nudge was scheduled for 28 Nov, so it is due now.
    await _make_request(service, due=date(2026, 12, 1))
    outcome = await service.run_due_reminders(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    assert outcome["due"] == 1
    assert outcome["sent"] == 0
    assert outcome["mail_configured"] is False
    assert "not_configured" in str(outcome["delivery"])
    reminders = await service.list_reminders(engagement_id=ENGAGEMENT_ID)
    assert reminders[0].status is ReminderStatus.SCHEDULED


# --- inbound email ----------------------------------------------------------------------


async def test_inbound_email_verifies_signature_and_assignee() -> None:
    service, _, _, _, _ = _service(
        config=PbcConfig(inbound_email_key="email-key", inbound_email_address="pbc@example.com")
    )
    payload = b'{"request_id": "r-1"}'
    good = hmac_module.new(b"email-key", payload, hashlib.sha256).hexdigest()
    assert service.verify_inbound_email(payload=payload, signature=good) is True
    assert service.verify_inbound_email(payload=payload, signature="bad") is False
    request = await _make_request(service)
    with pytest.raises(ValidationError):
        await service.inbound_email_upload(
            request_id=request.id,
            from_email=OTHER_EMAIL,
            filename="bank-statement.pdf",
            content=b"Bank Statement",
            mime_type="application/pdf",
        )
    recorded = await service.inbound_email_upload(
        request_id=request.id,
        from_email=CLIENT_EMAIL,
        filename="bank-statement.pdf",
        content=b"Bank Statement total $1,000.00",
        mime_type="application/pdf",
    )
    assert recorded.upload.uploaded_via.value == "email"
    assert recorded.auto_accepted is True


async def test_inbound_email_without_a_key_rejects_everything() -> None:
    service, _, _, _, _ = _service()
    assert service.verify_inbound_email(payload=b"x", signature="anything") is False
    assert service.setup().inbound_email_configured is False
    assert "heuristic" in service.setup().prescreen_mode
