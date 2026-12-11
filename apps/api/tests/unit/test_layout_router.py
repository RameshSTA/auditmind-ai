"""Router wiring tests for the Wave 7 layout endpoints — the routes exist at
the right paths, enforce engagement membership + roles, scope document
reads to the engagement's own documents, and surface the layout parse,
vision readings, review queue, and parser-backend status. The service
itself is faked; its behaviour is covered in ``test_layout_service.py``."""

from __future__ import annotations

from datetime import UTC, datetime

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
from auditmind_api.ingestion.domain.entities import Document, DocumentStatus
from auditmind_api.ingestion.domain.layout import (
    BoundingBox,
    LayoutBlock,
    LayoutPage,
    LayoutParse,
    LayoutSource,
    ParsedDocument,
    ParserBackend,
    ParseReviewItem,
    ReviewItemReason,
    ReviewItemStatus,
    VisionReading,
    VisionReadingStatus,
)
from auditmind_api.ingestion.interface.dependencies import (
    get_audit_recorder,
    get_ingestion_service,
)
from auditmind_api.ingestion.interface.layout_router import router as layout_router
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    NotFoundError,
    auditmind_error_handler,
)
from auditmind_api.shared.settings import Settings, get_settings

ENGAGEMENT_ID = "eng-1"
OTHER_ENGAGEMENT_ID = "eng-other"
USER_ID = "user-1"
DOC_ID = "doc-1"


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


def _document(engagement_id: str = ENGAGEMENT_ID) -> Document:
    return Document(
        id=DOC_ID,
        engagement_id=engagement_id,
        source_connector="manual_upload",
        original_filename="invoice.pdf",
        storage_uri="eng-1/doc-1__invoice.pdf",
        sha256_hash="abc",
        mime_type="application/pdf",
        status=DocumentStatus.PARSED,
        ingested_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        ingested_by=USER_ID,
    )


def _layout_parse() -> LayoutParse:
    page = LayoutPage(
        page_number=1,
        source=LayoutSource.NATIVE_TEXT,
        text="MERIDIAN LOGISTICS INC.\nInvoice Number: INV-10456",
        blocks=(
            LayoutBlock(
                kind="text",
                text="Invoice Number: INV-10456",
                bbox=BoundingBox(page_number=1, x0=0.05, y0=0.03, x1=0.95, y1=0.12),
                confidence=0.98,
                char_start=24,
                char_end=49,
            ),
        ),
        tables=(),
        mean_confidence=0.98,
    )
    return LayoutParse(
        id="parse-1",
        document_id=DOC_ID,
        engagement_id=ENGAGEMENT_ID,
        backend=ParserBackend.LOCAL,
        overall_confidence=0.98,
        has_handwriting=False,
        chart_estimate_count=0,
        vision_threshold=0.80,
        parsed=ParsedDocument(
            backend=ParserBackend.LOCAL,
            pages=(page,),
            text=page.text,
            overall_confidence=0.98,
        ),
        created_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
    )


def _vision_reading() -> VisionReading:
    return VisionReading(
        id="read-1",
        document_id=DOC_ID,
        engagement_id=ENGAGEMENT_ID,
        page_number=1,
        status=VisionReadingStatus.AGREEMENT,
        model_alias="audit-long-doc",
        llm_used=True,
        first_text="Total $100.00",
        second_text="Total $100.00",
        disagreements=(),
        note="Second reading, not ground truth.",
        created_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
    )


def _review_item() -> ParseReviewItem:
    return ParseReviewItem(
        id="item-1",
        document_id=DOC_ID,
        engagement_id=ENGAGEMENT_ID,
        item_kind="field",
        field_name="vendor",
        reason=ReviewItemReason.LOW_CONFIDENCE,
        confidence=0.90,
        snippet=None,
        status=ReviewItemStatus.PENDING,
        created_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
    )


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.records.append(dict(kwargs))


class FakeLayoutService:
    """Canned service: every method returns a fixed, honest value."""

    def __init__(self, recorder: FakeAuditRecorder | None = None) -> None:
        self.recorder = recorder
        self.items: dict[str, ParseReviewItem] = {"item-1": _review_item()}

    async def get_document(self, document_id: str) -> Document:
        if document_id != DOC_ID:
            raise NotFoundError(f"Document {document_id} not found.")
        return _document()

    async def get_layout_parse(self, document_id: str) -> LayoutParse:
        if document_id != DOC_ID:
            raise NotFoundError(f"No layout parse for document {document_id}.")
        return _layout_parse()

    async def list_vision_readings(self, document_id: str) -> list[VisionReading]:
        if document_id != DOC_ID:
            return []
        return [_vision_reading()]

    async def list_review_queue(self, engagement_id: str) -> list[ParseReviewItem]:
        return [
            item
            for item in self.items.values()
            if item.engagement_id == engagement_id and item.status is ReviewItemStatus.PENDING
        ]

    async def resolve_review_item(
        self, *, engagement_id: str, item_id: str, actor_id: str, resolution: str
    ) -> ParseReviewItem:
        from dataclasses import replace

        item = self.items.get(item_id)
        if item is None or item.engagement_id != engagement_id:
            raise NotFoundError(f"Review item {item_id} not found.")
        if item.status is not ReviewItemStatus.PENDING:
            from auditmind_api.shared.errors import ValidationError

            raise ValidationError(f"Review item {item_id} is already resolved.")
        resolved = replace(
            item,
            status=ReviewItemStatus.RESOLVED,
            resolution=resolution,
            resolved_by=actor_id,
            resolved_at=datetime.now(UTC),
        )
        self.items[item_id] = resolved
        return resolved


def _make_client(
    role: EngagementRole = EngagementRole.AUDITOR,
    recorder: FakeAuditRecorder | None = None,
) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(layout_router)
    service = FakeLayoutService(recorder)
    app.dependency_overrides[get_ingestion_service] = lambda: service
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(role)
    app.dependency_overrides[get_audit_recorder] = lambda: recorder or FakeAuditRecorder()
    app.dependency_overrides[get_settings] = lambda: Settings()
    return TestClient(app, raise_server_exceptions=False)


def test_get_layout_returns_pages_blocks_and_tables() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/documents/{DOC_ID}/layout")
    assert response.status_code == 200
    body = response.json()
    assert body["backend"] == "local"
    assert body["overall_confidence"] == 0.98
    assert body["has_handwriting"] is False
    assert len(body["pages"]) == 1
    assert body["pages"][0]["blocks"][0]["bbox"]["x0"] == 0.05


def test_get_layout_for_missing_document_404s() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/documents/no-such-doc/layout")
    assert response.status_code == 404


def test_list_vision_readings_labels_the_second_reading() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/documents/{DOC_ID}/vision-readings")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["status"] == "agreement"
    assert body[0]["model_alias"] == "audit-long-doc"
    assert body[0]["llm_used"] is True
    assert body[0]["is_second_reading"] is True


def test_review_queue_lists_pending_items() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/parse-review-queue")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["field_name"] == "vendor"
    assert body[0]["reason"] == "low_confidence"
    assert body[0]["status"] == "pending"


def test_resolve_review_item_records_the_decision_and_audit_log() -> None:
    recorder = FakeAuditRecorder()
    client = _make_client(recorder=recorder)
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/parse-review-queue/item-1/resolve",
        json={"resolution": "Confirmed against the bank statement."},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "resolved"
    assert body["resolution"] == "Confirmed against the bank statement."
    assert len(recorder.records) == 1
    assert recorder.records[0]["action"] == "ingestion.parse_review_item_resolved"


def test_resolve_review_item_requires_a_resolution() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/parse-review-queue/item-1/resolve",
        json={"resolution": "   "},
    )
    assert response.status_code == 422


def test_cae_can_read_the_queue_but_cannot_resolve() -> None:
    client = _make_client(role=EngagementRole.CAE)
    read = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/parse-review-queue")
    assert read.status_code == 200
    resolve = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/parse-review-queue/item-1/resolve",
        json={"resolution": "Confirmed."},
    )
    assert resolve.status_code == 403


def test_parser_backends_reports_configuration_honestly() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/parser-backends")
    assert response.status_code == 200
    body = response.json()
    backends = {row["backend"]: row for row in body["backends"]}
    assert backends["local"]["active"] is True
    assert backends["local"]["configured"] is True
    assert backends["llamaparse"]["configured"] is False
    assert "AUDITMIND_LLAMAPARSE_API_KEY" in backends["llamaparse"]["detail"]
    assert body["vision"]["model_alias"] == "audit-long-doc"
    assert body["vision"]["fallback_alias"] == "audit-primary"
    assert body["vision"]["gateway_configured"] is False
    assert "pilot" in body["vision"]["note"]
