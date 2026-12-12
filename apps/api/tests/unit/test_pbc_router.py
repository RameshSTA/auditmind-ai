"""Router wiring tests for the PBC portal endpoints — the routes exist at
the right paths, enforce engagement membership + roles on the auditor side,
scope the portal side to the magic link's own items, and surface the
prescreen result (verdict, confidence, extracted fields with source
snippets, gaps) on upload. The service itself is faked; its behaviour is
covered in ``test_pbc_service.py``."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, date, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.pbc.application.exceptions import PbcInvalidTokenError
from auditmind_api.pbc.application.services import SetupView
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
    RequestPriority,
    RequestStatus,
    UploadVia,
)
from auditmind_api.pbc.domain.magic_link import hash_magic_link_token
from auditmind_api.pbc.interface.dependencies import (
    get_pbc_service,
    set_pbc_token_context,
)
from auditmind_api.pbc.interface.router import router as pbc_router
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    auditmind_error_handler,
)

ENGAGEMENT_ID = "eng-1"
USER_ID = "user-1"
TOKEN = "portal-token-abc"
OTHER_TOKEN = "portal-token-other"


class FakeIdentityService:
    def __init__(self, role: EngagementRole = EngagementRole.AUDITOR) -> None:
        self.role = role

    async def require_membership(
        self, *, user_id: str, engagement_id: str, allowed_roles: object = None
    ) -> EngagementMembership:
        if allowed_roles is not None and self.role not in allowed_roles:
            raise AuthorizationError(f"Role {self.role.value} may not perform this action.")
        return EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=self.role,
            granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        )


async def _fake_db_user() -> User:
    return User(
        id=USER_ID,
        entra_object_id="entra-1",
        display_name="Test Auditor",
        email="auditor@example.com",
        created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
    )


def _request() -> PbcRequest:
    return PbcRequest(
        id="req-1",
        engagement_id=ENGAGEMENT_ID,
        period_label="FY2026",
        title="Bank statements",
        description="June bank statements",
        document_type_expected="bank_statement",
        assignee_name="Client",
        assignee_email="client@example.com",
        due_date=date(2026, 12, 20),
        status=RequestStatus.REQUESTED,
        priority=RequestPriority.HIGH,
    )


def _prescreen() -> PrescreenResult:
    from auditmind_api.pbc.domain.entities import ExtractedField

    return PrescreenResult(
        id="pre-1",
        upload_id="up-1",
        request_id="req-1",
        engagement_id=ENGAGEMENT_ID,
        verdict=PrescreenVerdict.MATCH,
        confidence=0.9,
        model_alias="audit-cheap",
        llm_used=False,
        extracted_fields=[
            ExtractedField(
                field="total_amount",
                value="$1,000.00",
                source_snippet="Total $1,000.00",
                confidence=0.8,
            )
        ],
        gaps=[],
        reasoning="Heuristic match.",
        status=PrescreenStatus.PENDING_REVIEW,
    )


class FakePbcService:
    """Canned service: every method returns a fixed, honest value."""

    def setup(self) -> SetupView:
        return SetupView(
            inbound_email_configured=False,
            inbound_email_address=None,
            prescreen_mode="heuristic (no LLM gateway configured)",
            prescreen_model_alias="audit-cheap",
            prescreen_confidence_threshold=0.70,
            ingestion_wired=False,
            reminder_mail_configured=False,
            magic_link_ttl_hours=168,
        )

    async def create_request(self, **kwargs: object) -> PbcRequest:
        return _request()

    async def list_requests(
        self, *, engagement_id: str, period_label: str | None = None
    ) -> list[PbcRequest]:
        return [_request()]

    async def get_request(self, request_id: str) -> PbcRequest:
        if request_id != "req-1":
            from auditmind_api.shared.errors import NotFoundError

            raise NotFoundError(f"Evidence request {request_id} not found.")
        return _request()

    async def waive_request(
        self, *, engagement_id: str, actor_id: str, request_id: str, reason: str
    ) -> PbcRequest:
        request = _request()
        return PbcRequest(
            **{**request.__dict__, "status": RequestStatus.WAIVED, "waived_reason": reason}
        )

    async def completeness(self, *, engagement_id: str, period_label: str | None = None) -> object:
        from auditmind_api.pbc.domain.entities import Completeness

        return Completeness(
            engagement_id=engagement_id,
            period_label=period_label,
            total=4,
            received=1,
            outstanding=2,
            overdue=1,
            waived=1,
            percent_complete=50.0,
        )

    async def upload(self, **kwargs: object) -> object:
        from auditmind_api.pbc.application.services import UploadRecorded

        return UploadRecorded(
            upload=PbcUpload(
                id="up-1",
                request_id="req-1",
                engagement_id=ENGAGEMENT_ID,
                filename="bank-statement.pdf",
                mime_type="application/pdf",
                sha256_hash="abc",
                version_number=1,
                uploaded_by=USER_ID,
                uploaded_via=UploadVia.PORTAL,
            ),
            prescreen=_prescreen(),
            auto_accepted=False,
        )

    async def list_uploads(
        self, *, engagement_id: str, request_id: str, include_superseded: bool = False
    ) -> list[PbcUpload]:
        recorded = await self.upload()
        from auditmind_api.pbc.application.services import UploadRecorded

        assert isinstance(recorded, UploadRecorded)
        return [recorded.upload]

    async def review_queue(self, *, engagement_id: str) -> list[PrescreenResult]:
        return [_prescreen()]

    async def accept_prescreen(
        self, *, engagement_id: str, actor_id: str, prescreen_id: str
    ) -> PrescreenResult:
        prescreen = _prescreen()
        return PrescreenResult(**{**prescreen.__dict__, "status": PrescreenStatus.ACCEPTED})

    async def reject_prescreen(
        self, *, engagement_id: str, actor_id: str, prescreen_id: str, reason: str
    ) -> PrescreenResult:
        prescreen = _prescreen()
        return PrescreenResult(**{**prescreen.__dict__, "status": PrescreenStatus.REJECTED})

    async def add_comment(self, **kwargs: object) -> PbcComment:
        return PbcComment(
            id="com-1",
            request_id="req-1",
            engagement_id=ENGAGEMENT_ID,
            author_kind="auditor",
            author_label="Test Auditor",
            author_id=USER_ID,
            body=str(kwargs.get("body", "")),
        )

    async def list_comments(self, *, engagement_id: str, request_id: str) -> list[PbcComment]:
        return [await self.add_comment(body="hello")]

    async def create_template_from_period(self, **kwargs: object) -> PbcTemplate:
        from auditmind_api.pbc.domain.entities import PbcTemplateItem

        return PbcTemplate(
            id="tpl-1",
            engagement_id=ENGAGEMENT_ID,
            name="FY2026 template",
            period_label="FY2027",
            items=[
                PbcTemplateItem(
                    title="Bank statements",
                    document_type_expected="bank_statement",
                )
            ],
        )

    async def list_templates(self, *, engagement_id: str) -> list[PbcTemplate]:
        return [await self.create_template_from_period()]

    async def roll_forward(self, **kwargs: object) -> list[PbcRequest]:
        return [_request()]

    async def create_magic_link(self, **kwargs: object) -> object:
        from auditmind_api.pbc.application.services import MagicLinkIssued

        link = MagicLink(
            id="link-1",
            engagement_id=ENGAGEMENT_ID,
            assignee_email="client@example.com",
            assignee_name="Client",
            token_hash=hash_magic_link_token(TOKEN),
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        return MagicLinkIssued(link=link, token=TOKEN, url_path=f"/portal/{TOKEN}")

    async def list_magic_links(self, *, engagement_id: str) -> list[MagicLink]:
        issued = await self.create_magic_link()
        from auditmind_api.pbc.application.services import MagicLinkIssued

        assert isinstance(issued, MagicLinkIssued)
        return [issued.link]

    async def revoke_magic_link(
        self, *, engagement_id: str, actor_id: str, link_id: str
    ) -> MagicLink:
        issued = await self.create_magic_link()
        from auditmind_api.pbc.application.services import MagicLinkIssued

        assert isinstance(issued, MagicLinkIssued)
        return MagicLink(**{**issued.link.__dict__, "revoked": True})

    async def list_reminders(self, *, engagement_id: str) -> list[PbcReminder]:
        return [
            PbcReminder(
                id="rem-1",
                request_id="req-1",
                engagement_id=ENGAGEMENT_ID,
                kind=ReminderKind.DUE_SOON,
                scheduled_for=datetime.now(UTC),
            )
        ]

    async def schedule_reminder(self, **kwargs: object) -> PbcReminder:
        return PbcReminder(
            id="rem-1",
            request_id="req-1",
            engagement_id=ENGAGEMENT_ID,
            kind=ReminderKind.DUE_SOON,
            scheduled_for=datetime.now(UTC),
        )

    async def run_due_reminders(self, *, engagement_id: str, actor_id: str) -> dict[str, object]:
        return {
            "due": 1,
            "sent": 0,
            "mail_configured": False,
            "delivery": "not_configured — no mail service is wired",
            "reminder_ids": ["rem-1"],
        }

    # --- portal (magic-link scoped) -------------------------------------------

    async def portal_requests(self, *, token: str) -> tuple[MagicLink, list[PbcRequest]]:
        link = await self._portal_link(token)
        return link, [_request()]

    async def portal_completeness(self, *, token: str) -> object:
        await self._portal_link(token)
        return await self.completeness(engagement_id=ENGAGEMENT_ID)

    async def portal_add_comment(self, *, token: str, request_id: str, body: str) -> PbcComment:
        await self._portal_link(token)
        return PbcComment(
            id="com-2",
            request_id=request_id,
            engagement_id=ENGAGEMENT_ID,
            author_kind="client",
            author_label="Client",
            author_id="link-1",
            body=body,
        )

    async def portal_list_comments(self, *, token: str, request_id: str) -> list[PbcComment]:
        await self._portal_link(token)
        return [await self.portal_add_comment(token=token, request_id=request_id, body="hi")]

    async def portal_list_uploads(self, *, token: str, request_id: str) -> list[PbcUpload]:
        await self._portal_link(token)
        return await self.list_uploads(
            engagement_id=ENGAGEMENT_ID, request_id=request_id, include_superseded=True
        )

    async def portal_upload(self, **kwargs: object) -> object:
        await self._portal_link(str(kwargs.get("token", "")))
        return await self.upload()

    async def _portal_link(self, token: str) -> MagicLink:
        if token != TOKEN:
            raise PbcInvalidTokenError("This link is not valid.")
        issued = await self.create_magic_link()
        from auditmind_api.pbc.application.services import MagicLinkIssued

        assert isinstance(issued, MagicLinkIssued)
        return issued.link

    # --- inbound email ---------------------------------------------------------

    def verify_inbound_email(self, *, payload: bytes, signature: str) -> bool:
        expected = hmac.new(b"email-key", payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())

    async def inbound_email_upload(self, **kwargs: object) -> object:
        return await self.upload()


def _make_client(role: EngagementRole = EngagementRole.AUDITOR) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(pbc_router)
    app.dependency_overrides[get_pbc_service] = FakePbcService
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(role)
    app.dependency_overrides[set_pbc_token_context] = lambda token: None
    return TestClient(app, raise_server_exceptions=False)


def test_setup_checklist_reports_heuristic_prescreen() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/pbc/setup")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["prescreen_model_alias"] == "audit-cheap"
    assert "heuristic" in body["prescreen_mode"]
    assert body["ingestion_wired"] is False
    assert "free" in body["client_seats"]


def test_create_request_and_completeness() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/requests",
        json={
            "title": "Bank statements",
            "document_type_expected": "bank_statement",
            "assignee_email": "client@example.com",
            "due_date": "2026-12-20",
            "priority": "high",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["effective_status"] == "requested"
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/pbc/completeness")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 4
    assert body["percent_complete"] == 50.0
    assert body["overdue"] == 1


def test_cae_can_read_but_cannot_create_requests() -> None:
    client = _make_client(role=EngagementRole.CAE)
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/pbc/requests")
    assert response.status_code == 200, response.text
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/requests",
        json={"title": "Bank statements"},
    )
    assert response.status_code == 403, response.text


def test_upload_returns_prescreen_with_source_snippet() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/requests/req-1/upload",
        files={"file": ("bank-statement.pdf", b"Bank Statement", "application/pdf")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["auto_accepted"] is False
    prescreen = body["prescreen"]
    assert prescreen["verdict"] == "match"
    assert prescreen["model_alias"] == "audit-cheap"
    assert prescreen["llm_used"] is False
    # A confident match needs no human judgement on the verdict itself —
    # it is only still pending here because the fake has no ingestion
    # bridge wired, so it could not auto-accept (see test_pbc_service).
    assert prescreen["needs_human_review"] is False
    field = prescreen["extracted_fields"][0]
    assert field["value"] == "$1,000.00"
    assert "$1,000.00" in field["source_snippet"]


def test_review_queue_accept_and_reject() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/pbc/prescreens/review-queue")
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/pbc/prescreens/pre-1/accept")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/prescreens/pre-1/reject",
        json={"reason": "Wrong period."},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "rejected"


def test_magic_link_create_returns_token_once_and_never_the_hash() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/magic-links",
        json={"assignee_email": "client@example.com", "assignee_name": "Client"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token"] == TOKEN
    assert body["url_path"] == f"/portal/{TOKEN}"
    assert "token_hash" not in body
    assert hash_magic_link_token(TOKEN) not in response.text


def test_portal_lists_only_the_links_own_items() -> None:
    client = _make_client()
    response = client.get(f"/v1/pbc/portal/{TOKEN}/requests")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assignee_email"] == "client@example.com"
    assert len(body["requests"]) == 1
    response = client.get(f"/v1/pbc/portal/{OTHER_TOKEN}/requests")
    assert response.status_code == 401, response.text
    response = client.get(f"/v1/pbc/portal/{TOKEN}/completeness")
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 4


def test_portal_upload_and_comment() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/pbc/portal/{TOKEN}/requests/req-1/upload",
        files={"file": ("bank-statement.pdf", b"Bank Statement", "application/pdf")},
    )
    assert response.status_code == 200, response.text
    assert "flagged above" in response.json()["note"]
    response = client.post(
        f"/v1/pbc/portal/{TOKEN}/requests/req-1/comments",
        json={"body": "Uploaded — see v2."},
    )
    assert response.status_code == 200, response.text
    assert response.json()["author_kind"] == "client"


def test_templates_roll_forward_and_reminders() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/templates",
        json={
            "name": "FY2026 template",
            "period_label": "FY2026",
            "new_period_label": "FY2027",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["title"] == "Bank statements"
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/pbc/templates/tpl-1/roll-forward",
        json={"period_label": "FY2027", "due_date": "2027-06-30"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    assert "assignee is blank" in response.json()["note"]
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/pbc/reminders/run-due")
    assert response.status_code == 200, response.text
    assert response.json()["sent"] == 0
    assert "not_configured" in response.json()["delivery"]


def test_inbound_email_rejects_bad_signature_and_accepts_good_one() -> None:
    client = _make_client()
    payload = (
        b'{"request_id": "req-1", "from_email": "client@example.com", '
        b'"filename": "bank-statement.pdf", "mime_type": "application/pdf", '
        b'"content_base64": "QmFuayBTdGF0ZW1lbnQ="}'
    )
    response = client.post(
        "/v1/pbc/inbound-email",
        content=payload,
        headers={"x-pbc-signature": "bad-signature"},
    )
    assert response.status_code == 401, response.text
    signature = hmac.new(b"email-key", payload, hashlib.sha256).hexdigest()
    response = client.post(
        "/v1/pbc/inbound-email",
        content=payload,
        headers={"x-pbc-signature": signature},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"
