"""Router wiring tests for the CSV/Excel transaction file-import endpoint — the
route exists at the right path, enforces membership, and returns the import
summary shape. The import logic itself is covered in
``test_transaction_file_import.py``.
"""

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
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import Transaction
from auditmind_api.risk.interface.dependencies import get_risk_service
from auditmind_api.risk.interface.router import router as risk_router
from auditmind_api.shared.errors import AuditMindError, auditmind_error_handler

CSV_HEADER = "vendor,invoice_no,date,amount,bank_account\n"
GOOD_CSV = (
    CSV_HEADER
    + "Acme Supplies,INV-77821,2026-01-10,5000.00,12-3456\n"
    + "Meridian Logistics,INV-10456,2026-02-09,2321.70,98-7654\n"
)


class FakeTransactionRepository:
    def __init__(self) -> None:
        self.transactions: dict[str, Transaction] = {}

    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]:
        for t in transactions:
            self.transactions[t.id] = t
        return transactions

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]:
        return [t for t in self.transactions.values() if t.engagement_id == engagement_id]


class _Stub:
    pass


class FakeAuditTrailRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, object] | None,
        after_state: dict[str, object] | None,
    ) -> None:
        self.events.append({"action": action, "after_state": after_state})


class FakeIdentityService:
    async def require_membership(
        self, *, user_id: str, engagement_id: str, allowed_roles: object = None
    ) -> EngagementMembership:
        return EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=EngagementRole.AUDITOR,
            granted_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
        )


async def _fake_db_user() -> User:
    return User(
        id="user-1",
        entra_object_id="entra-1",
        display_name="Test User",
        email="test@example.com",
        created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
    )


def _make_client() -> TestClient:
    service = RiskService(
        transaction_repository=FakeTransactionRepository(),  # type: ignore[arg-type]
        anomaly_repository=_Stub(),  # type: ignore[arg-type]
        audit_recorder=FakeAuditTrailRecorder(),  # type: ignore[arg-type]
        risk_score_repository=_Stub(),  # type: ignore[arg-type]
        vendor_centrality_source=_Stub(),  # type: ignore[arg-type]
    )
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(risk_router)
    app.dependency_overrides[get_risk_service] = lambda: service
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService()
    return TestClient(app, raise_server_exceptions=False)


def test_import_file_route_returns_summary() -> None:
    client = _make_client()
    response = client.post(
        "/v1/engagements/eng-1/transactions/import-file",
        files={"file": ("ap-export.csv", GOOD_CSV.encode(), "text/csv")},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["filename"] == "ap-export.csv"
    assert body["total_rows"] == 2
    assert body["imported_count"] == 2
    assert body["rejected_rows"] == []


def test_import_file_route_reports_rejected_rows() -> None:
    client = _make_client()
    csv_text = (
        CSV_HEADER
        + "Acme Supplies,INV-77821,2026-01-10,5000.00,12-3456\n"
        + "Meridian Logistics,INV-10456,not-a-date,2321.70,98-7654\n"
    )
    response = client.post(
        "/v1/engagements/eng-1/transactions/import-file",
        files={"file": ("ap-export.csv", csv_text.encode(), "text/csv")},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["total_rows"] == 2
    assert body["imported_count"] == 1
    assert len(body["rejected_rows"]) == 1
    assert body["rejected_rows"][0]["row_number"] == 3


def test_import_file_route_rejects_unsupported_type() -> None:
    client = _make_client()
    response = client.post(
        "/v1/engagements/eng-1/transactions/import-file",
        files={"file": ("export.xls", b"not a real xls", "application/vnd.ms-excel")},
    )

    assert response.status_code == 422
