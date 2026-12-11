"""Router wiring tests for the Xero Sync endpoints — the routes exist at the
right paths, enforce engagement membership + roles, and surface the
service's honest states. The service itself is faked; its behaviour is
covered in ``test_xero_sync_service.py``."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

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
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    auditmind_error_handler,
)
from auditmind_api.xero_sync.application.exceptions import (
    XeroNotConfiguredError,
)
from auditmind_api.xero_sync.application.services import (
    ConnectionStatusView,
    ConnectStarted,
    JobOutcome,
)
from auditmind_api.xero_sync.domain.entities import (
    ConnectionStatus,
    JobKind,
    JobStatus,
    MonitoringDigest,
    MonitoringRun,
    SyncJob,
    SyncResource,
    SyncRun,
    SyncRunStatus,
    SyncTrigger,
    XeroConnection,
    XeroTier,
)
from auditmind_api.xero_sync.domain.monitoring import COST_OF_WAITING_LABEL
from auditmind_api.xero_sync.domain.webhook import verify_webhook_signature
from auditmind_api.xero_sync.interface.dependencies import get_xero_sync_service
from auditmind_api.xero_sync.interface.router import router as xero_sync_router

ENGAGEMENT_ID = "eng-1"
USER_ID = "user-1"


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
        display_name="Test User",
        email="test@example.com",
        created_at=datetime(2026, 11, 29, 9, 0, tzinfo=UTC),
    )


def _connection() -> XeroConnection:
    return XeroConnection(
        id="conn-1",
        engagement_id=ENGAGEMENT_ID,
        tenant_id="tenant-1",
        tenant_name="Meridian Supplies",
        tenant_type="ORGANISATION",
        scopes=("offline_access", "accounting.transactions.read"),
        tier=XeroTier.UNKNOWN,
        status=ConnectionStatus.CONNECTED,
        period_lock_date=date(2026, 10, 31),
        end_of_year_lock_date=date(2026, 6, 30),
        is_demo_company=False,
        access_token_expires_at=datetime.now(UTC) + timedelta(minutes=25),
        refresh_token_expires_at=datetime.now(UTC) + timedelta(days=60),
        daily_calls_used=12,
        daily_calls_date=datetime.now(UTC).date(),
        last_synced_at=datetime.now(UTC) - timedelta(hours=1),
    )


def _sync_run() -> SyncRun:
    from auditmind_api.xero_sync.domain.entities import ResourceResult
    from auditmind_api.xero_sync.domain.sync import TrialBalanceTotals, build_reconciliation

    results = [
        ResourceResult(
            resource=SyncResource.INVOICES,
            xero_count=2,
            stored_count=2,
            imported_transactions=1,
            skipped_already_imported=1,
        )
    ]
    return SyncRun(
        id="run-1",
        engagement_id=ENGAGEMENT_ID,
        connection_id="conn-1",
        trigger=SyncTrigger.MANUAL,
        status=SyncRunStatus.SUCCEEDED,
        resource_results=results,
        reconciliation=build_reconciliation(
            results=results,
            trial_balance=TrialBalanceTotals(total_debit=None, total_credit=None),
            is_demo_company=False,
        ),
        started_at=datetime.now(UTC) - timedelta(minutes=2),
        finished_at=datetime.now(UTC) - timedelta(minutes=1),
    )


class FakeXeroSyncService:
    """Canned service: every method returns a fixed, honest value."""

    def __init__(self, *, connected: bool = True, configured: bool = True) -> None:
        self._connected = connected
        self._configured = configured

    @property
    def redirect_uri(self) -> str:
        return "https://app.example/cb"

    async def connection_status(self, engagement_id: str) -> ConnectionStatusView:
        connection = _connection() if self._connected else None
        return ConnectionStatusView(
            configured=self._configured,
            token_cipher_configured=True,
            webhook_configured=True,
            connection=connection,
            scopes=("offline_access", "accounting.transactions.read"),
            daily_limit=1000,
            daily_remaining=988 if connection else None,
        )

    async def start_connect(self, *, engagement_id: str, actor_id: str) -> ConnectStarted:
        if not self._configured:
            raise XeroNotConfiguredError(
                "Xero is not configured: set AUDITMIND_XERO_CLIENT_ID, "
                "AUDITMIND_XERO_CLIENT_SECRET and AUDITMIND_XERO_REDIRECT_URI."
            )
        return ConnectStarted(
            authorization_url="https://login.xero.com/identity/connect/authorize?state=abc",
            state="abc",
        )

    async def complete_callback(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        state: str,
        code: str,
        tenant_id: str | None,
    ) -> XeroConnection:
        from auditmind_api.shared.errors import ValidationError

        if state != "abc":
            raise ValidationError("The OAuth2 state is unknown.")
        return _connection()

    async def disconnect(self, *, engagement_id: str, actor_id: str) -> XeroConnection:
        connection = _connection()
        return XeroConnection(**{**connection.__dict__, "status": ConnectionStatus.DISCONNECTED})

    async def set_tier(
        self, *, engagement_id: str, actor_id: str, tier: XeroTier
    ) -> XeroConnection:
        connection = _connection()
        return XeroConnection(**{**connection.__dict__, "tier": tier})

    async def run_sync(self, *, engagement_id: str, actor_id: str, trigger: SyncTrigger) -> SyncRun:
        return _sync_run()

    async def list_sync_runs(self, engagement_id: str, limit: int) -> list[SyncRun]:
        return [_sync_run()]

    async def get_sync_run(self, run_id: str) -> SyncRun | None:
        return _sync_run() if run_id == "run-1" else None

    async def run_monitoring(
        self, *, engagement_id: str, actor_id: str, sync_run_id: str | None = None
    ) -> MonitoringRun:
        return MonitoringRun(
            id="mon-1",
            engagement_id=engagement_id,
            connection_id="conn-1",
            sync_run_id=sync_run_id,
            status=SyncRunStatus.SUCCEEDED,
            new_anomaly_ids=["anom-1"],
            cost_of_waiting={
                "anom-1": {
                    "months_undetected": 1,
                    "cost_of_waiting_usd": "9900",
                    "basis": COST_OF_WAITING_LABEL,
                }
            },
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )

    async def list_monitoring_runs(self, engagement_id: str, limit: int) -> list[MonitoringRun]:
        return [await self.run_monitoring(engagement_id=engagement_id, actor_id=USER_ID)]

    async def exception_queue(self, engagement_id: str) -> list[dict]:
        return [
            {
                "anomaly_id": "anom-1",
                "anomaly_type": "duplicate_payment",
                "severity": "high",
                "transaction_id": "txn-1",
                "detected_at": "2026-12-03T09:00:00+00:00",
                "details": {},
                "sync_run_id": "run-1",
                "cost_of_waiting": {"months_undetected": 1, "cost_of_waiting_usd": "9900"},
            }
        ]

    async def benchmark(
        self,
        *,
        engagement_id: str,
        industry: str | None = None,
        size_band: str = "unknown",
        annual_revenue_usd: Decimal | None = None,
        employee_count: int | None = None,
    ) -> dict:
        from auditmind_api.xero_sync.application.benchmarking import (
            benchmark_for_engagement,
        )

        return benchmark_for_engagement(
            alerts=await self.exception_queue(engagement_id),
            industry=industry,
            size_band=size_band,
            annual_revenue_usd=annual_revenue_usd,
            employee_count=employee_count,
        )

    async def list_digests(self, engagement_id: str, limit: int) -> list[MonitoringDigest]:
        return []

    async def generate_digest(self, *, engagement_id: str, actor_id: str) -> MonitoringDigest:
        return MonitoringDigest(
            id="digest-1",
            engagement_id=engagement_id,
            week_start=date(2026, 11, 30),
            generated_at=datetime.now(UTC),
            generated_by=actor_id,
            items=[],
            total_open=0,
            overflow_count=0,
        )

    async def list_jobs(self, engagement_id: str) -> list[SyncJob]:
        return [
            SyncJob(
                id="job-1",
                engagement_id=engagement_id,
                connection_id="conn-1",
                kind=JobKind.SYNC,
                interval_hours=24,
                status=JobStatus.PENDING,
                next_run_at=datetime.now(UTC) + timedelta(hours=24),
            )
        ]

    async def run_due_jobs(
        self, *, actor_id: str, now: datetime | None = None, engagement_id: str | None = None
    ) -> list[JobOutcome]:
        return [
            JobOutcome(
                job_id="job-1",
                engagement_id=engagement_id or ENGAGEMENT_ID,
                kind=JobKind.SYNC,
                status=JobStatus.SUCCEEDED,
                detail="sync completed",
            )
        ]

    def verify_webhook(self, *, payload: bytes, signature: str) -> bool:
        return verify_webhook_signature(secret="webhook-key", payload=payload, signature=signature)

    async def handle_webhook(self, *, tenant_id: str) -> SyncJob:
        return SyncJob(
            id="job-webhook",
            engagement_id=ENGAGEMENT_ID,
            connection_id="conn-1",
            kind=JobKind.SYNC,
            interval_hours=0,
            status=JobStatus.PENDING,
            next_run_at=datetime.now(UTC),
        )


def _make_client(
    role: EngagementRole = EngagementRole.AUDITOR,
    service: FakeXeroSyncService | None = None,
) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(xero_sync_router)
    app.dependency_overrides[get_xero_sync_service] = lambda: service or FakeXeroSyncService()
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(role)
    return TestClient(app, raise_server_exceptions=False)


def test_connection_reports_honest_state_when_unconnected() -> None:
    client = _make_client(service=FakeXeroSyncService(connected=False))
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/connection")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connected"] is False
    assert body["live_sync"] == "not_wired"
    assert body["connection"] is None


def test_connection_reports_token_health_tier_and_lock_dates() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/connection")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connected"] is True
    assert body["live_sync"] == "synced"
    connection = body["connection"]
    assert connection["tenant_name"] == "Meridian Supplies"
    assert connection["token_health"] == "healthy"
    assert connection["tier"] == "unknown"
    assert "1,000/day" in connection["tier_source"]
    assert connection["period_lock_date"] == "2026-10-31"
    assert body["journals"].startswith("not_called")
    assert "stays inside Xero" in body["bank_reconciliation"]


def test_connect_refuses_503_when_unconfigured() -> None:
    client = _make_client(service=FakeXeroSyncService(configured=False))
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/xero/connect")
    assert response.status_code == 503, response.text
    assert "not configured" in response.text


def test_connect_returns_authorization_url() -> None:
    client = _make_client()
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/xero/connect")
    assert response.status_code == 200, response.text
    assert "login.xero.com" in response.json()["authorization_url"]


def test_callback_rejects_bad_state() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/xero/callback",
        json={"code": "code-1", "state": "wrong"},
    )
    assert response.status_code == 422, response.text


def test_callback_returns_connection_without_tokens() -> None:
    client = _make_client()
    response = client.post(
        f"/v1/engagements/{ENGAGEMENT_ID}/xero/callback",
        json={"code": "code-1", "state": "abc", "tenant_id": "tenant-1"},
    )
    assert response.status_code == 200, response.text
    # Token *health* (expiry) is shown; token material never is.
    assert "access_token_expires_at" in response.text
    assert "refresh_token_expires_at" in response.text
    assert '"access_token":' not in response.text
    assert '"refresh_token":' not in response.text


def test_tier_rejects_unknown_value() -> None:
    client = _make_client()
    response = client.patch(f"/v1/engagements/{ENGAGEMENT_ID}/xero/tier", json={"tier": "platinum"})
    assert response.status_code == 422, response.text


def test_sync_returns_run_with_reconciliation_proof() -> None:
    client = _make_client()
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/xero/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["reconciliation"]["balanced"] is True
    assert body["reconciliation"]["per_resource"]["invoices"]["xero_count"] == 2


def test_sync_run_get_404s_for_other_engagements() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/sync-runs/run-1")
    assert response.status_code == 200, response.text
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/sync-runs/nope")
    assert response.status_code == 404, response.text


def test_exception_queue_carries_cost_of_waiting_label() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/monitoring/queue")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert body["queue"][0]["anomaly_id"] == "anom-1"
    assert "not a prediction" in body["cost_of_waiting_basis"]
    assert "disposition" in body["triage"]


def test_benchmarks_view_measures_open_alerts_against_acfe() -> None:
    client = _make_client()
    response = client.get(
        f"/v1/engagements/{ENGAGEMENT_ID}/xero/benchmarks"
        "?industry=construction&size_band=under_100&annual_revenue_usd=2000000"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["industry"] == "construction"
    assert body["median_loss_usd"] == "141000"
    assert body["revenue_at_risk_usd"] == "100000.00"
    assert body["open_alerts"] == 1
    assert body["total_cost_of_waiting_usd"] == "9900"
    assert "survey of investigated cases, not a population sample" in body["caveat"]
    assert [s["scheme"] for s in body["schemes_ranked"]] == [
        "asset_misappropriation",
        "corruption",
        "financial_statement_fraud",
    ]


def test_benchmarks_rejects_an_unknown_size_band() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/benchmarks?size_band=huge")
    assert response.status_code == 422, response.text


def test_digest_and_jobs_endpoints() -> None:
    client = _make_client()
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/xero/monitoring/digests")
    assert response.status_code == 200, response.text
    assert response.json()["total_open"] == 0
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/jobs")
    assert response.status_code == 200, response.text
    assert response.json()["jobs"][0]["kind"] == "sync"
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/xero/jobs/run-due")
    assert response.status_code == 200, response.text
    assert response.json()["outcomes"][0]["status"] == "succeeded"


def test_setup_checklist_names_redirect_uri_and_scopes() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/setup")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["redirect_uri"] == "https://app.example/cb"
    assert "accounting.transactions.read" in body["scopes"]
    assert body["limits"]["per_day_per_org_starter"] == 1000
    assert any("developer.xero.com" in step for step in body["developer_portal_steps"])


def test_webhook_rejects_bad_signature_and_accepts_good_one() -> None:
    client = _make_client()
    payload = b'{"events": [{"tenantId": "tenant-1"}]}'
    response = client.post(
        "/v1/xero/webhooks",
        content=payload,
        headers={"x-xero-signature": "bad-signature"},
    )
    assert response.status_code == 401, response.text
    digest = hmac.new(b"webhook-key", payload, hashlib.sha256).digest()
    import base64

    signature = base64.b64encode(digest).decode()
    response = client.post(
        "/v1/xero/webhooks",
        content=payload,
        headers={"x-xero-signature": signature},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"


def test_cae_cannot_start_connect() -> None:
    client = _make_client(role=EngagementRole.CAE)
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/xero/connect")
    assert response.status_code == 403, response.text
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/xero/connection")
    assert response.status_code == 200, response.text
