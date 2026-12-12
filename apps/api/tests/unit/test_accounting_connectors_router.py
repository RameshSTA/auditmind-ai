"""Router wiring tests for the Xero/MYOB integration endpoints — the status
route exists at the right path and reports the honest not-wired state, and
the legacy ``/integrations/{provider}/connect|callback|sync`` write routes
are gone (deleted: they issued unstored state, discarded exchanged tokens,
and always refused sync — the real surfaces are ``/xero/*`` and
``/accounting/*``). The connector logic itself is covered in
``test_accounting_connectors.py``.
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
from auditmind_api.ingestion.infrastructure.connectors import AccountingConnectorConfig
from auditmind_api.ingestion.infrastructure.connectors.myob import MyobConnector
from auditmind_api.ingestion.infrastructure.connectors.xero import XeroConnector
from auditmind_api.ingestion.interface.dependencies import (
    get_myob_connector,
    get_xero_connector,
)
from auditmind_api.ingestion.interface.router import router as ingestion_router
from auditmind_api.shared.errors import AuditMindError, auditmind_error_handler

UNCONFIGURED = AccountingConnectorConfig(client_id="", client_secret="", redirect_uri="")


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
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(ingestion_router)
    app.dependency_overrides[get_xero_connector] = lambda: XeroConnector(UNCONFIGURED)
    app.dependency_overrides[get_myob_connector] = lambda: MyobConnector(UNCONFIGURED)
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService()
    return TestClient(app, raise_server_exceptions=False)


def test_status_reports_not_wired_and_unconfigured() -> None:
    client = _make_client()
    response = client.get("/v1/engagements/eng-1/integrations/accounting")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["providers"]["xero"]["configured"] is False
    assert body["providers"]["xero"]["live_sync"] == "not_wired"
    assert "accounting.transactions.read" in body["providers"]["xero"]["scopes"]
    assert body["providers"]["myob"]["configured"] is False
    assert body["providers"]["myob"]["live_sync"] == "not_wired"
    assert "sme-purchase" in body["providers"]["myob"]["scopes"]
    assert "import-file" in body["working_path"]["csv_excel_import"]


def test_legacy_integration_write_routes_are_gone() -> None:
    """The connect/callback/sync dead-ends were deleted, not 410'd: no caller
    in the repo (API, agent-orchestrator, web BFF) ever referenced them — the
    web BFF callback already calls ``/accounting/{provider}/callback`` — so
    there is nothing to redirect. A request to any of them is a 404, and the
    response points nowhere because the live routes are documented on the
    status endpoint's replacement surfaces (``/xero/*``, ``/accounting/*``)."""
    client = _make_client()
    for provider in ("xero", "myob"):
        for method, path, kwargs in (
            ("post", f"/v1/engagements/eng-1/integrations/{provider}/connect", {}),
            (
                "post",
                f"/v1/engagements/eng-1/integrations/{provider}/callback",
                {"json": {"code": "some-code"}},
            ),
            ("post", f"/v1/engagements/eng-1/integrations/{provider}/sync", {}),
        ):
            response = getattr(client, method)(path, **kwargs)
            assert response.status_code == 404, (method, path, response.text)
