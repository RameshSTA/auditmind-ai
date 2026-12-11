"""Router wiring tests for the Accounting Sync and Scheduler endpoints —
the routes exist at the right paths, enforce engagement membership +
roles, and surface the services' honest states. The services themselves
are faked; their behaviour is covered in ``test_accounting_sync_service.py``
and ``test_scheduler_service.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from auditmind_api.accounting_sync.application.services import (
    ConnectionStatusView,
)
from auditmind_api.accounting_sync.domain.entities import (
    AccountingConnection,
    ConnectionStatus,
    JobKind,
    JobStatus,
    Provider,
    ResourceResult,
    SyncJob,
    SyncResource,
    SyncRun,
    SyncRunStatus,
    SyncTrigger,
)
from auditmind_api.accounting_sync.domain.sync import (
    TrialBalanceTotals,
    build_reconciliation,
)
from auditmind_api.accounting_sync.interface.dependencies import (
    get_accounting_sync_service,
)
from auditmind_api.accounting_sync.interface.router import (
    router as accounting_sync_router,
)
from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.scheduler.application.services import SchedulerPassResult
from auditmind_api.scheduler.domain.entities import (
    ScheduledJobView,
    SchedulerRun,
    SchedulerRunKind,
    SchedulerRunStatus,
)
from auditmind_api.scheduler.interface.dependencies import get_scheduler_service
from auditmind_api.scheduler.interface.router import router as scheduler_router
from auditmind_api.shared.errors import (
    AuditMindError,
    AuthorizationError,
    auditmind_error_handler,
)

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


def _connection(provider: Provider = Provider.QUICKBOOKS) -> AccountingConnection:
    return AccountingConnection(
        id="conn-1",
        engagement_id=ENGAGEMENT_ID,
        provider=provider,
        tenant_id="realm-1",
        tenant_name="Acme Pty Ltd",
        scopes=("com.intuit.quickbooks.accounting",),
        status=ConnectionStatus.CONNECTED,
        is_demo_company=True,
        is_sandbox=True,
        access_token_expires_at=datetime.now(UTC) + timedelta(minutes=25),
        refresh_token_expires_at=datetime.now(UTC) + timedelta(days=90),
        calls_used=12,
        calls_date=datetime.now(UTC).date(),
        last_synced_at=datetime.now(UTC) - timedelta(hours=1),
    )


def _sync_run() -> SyncRun:
    results = [
        ResourceResult(
            resource=SyncResource.INVOICES,
            provider_count=2,
            stored_count=2,
            imported_transactions=1,
            skipped_already_imported=1,
        )
    ]
    return SyncRun(
        id="run-1",
        engagement_id=ENGAGEMENT_ID,
        provider=Provider.QUICKBOOKS,
        connection_id="conn-1",
        trigger=SyncTrigger.MANUAL,
        status=SyncRunStatus.SUCCEEDED,
        resource_results=results,
        reconciliation=build_reconciliation(
            results=results,
            trial_balance=TrialBalanceTotals(total_debit=None, total_credit=None),
            is_demo_company=True,
        ),
        started_at=datetime.now(UTC) - timedelta(minutes=2),
        finished_at=datetime.now(UTC) - timedelta(minutes=1),
    )


class FakeAccountingSyncService:
    def __init__(self, *, connected: bool = True, configured: bool = True) -> None:
        self._connected = connected
        self._configured = configured

    async def connection_status(
        self, engagement_id: str, provider: Provider
    ) -> ConnectionStatusView:
        connection = _connection(provider) if self._connected else None
        return ConnectionStatusView(
            provider=provider,
            configured=self._configured,
            token_cipher_configured=True,
            connection=connection,
            scopes=("com.intuit.quickbooks.accounting",),
            calls_per_second=10,
            calls_per_minute=500,
            daily_limit=None,
            daily_remaining=None,
        )

    def redirect_uri(self, provider: Provider) -> str:
        return ""

    async def run_sync(
        self,
        *,
        engagement_id: str,
        provider: Provider,
        actor_id: str,
        trigger: SyncTrigger,
    ) -> SyncRun:
        return _sync_run()

    async def list_sync_runs(
        self, engagement_id: str, provider: Provider, limit: int
    ) -> list[SyncRun]:
        return [_sync_run()]

    async def exception_queue(self, engagement_id: str, provider: Provider) -> list[dict]:
        return []

    async def list_jobs(
        self, engagement_id: str, provider: Provider | None = None
    ) -> list[SyncJob]:
        return [
            SyncJob(
                id="job-1",
                engagement_id=engagement_id,
                provider=Provider.QUICKBOOKS,
                connection_id="conn-1",
                kind=JobKind.SYNC,
                interval_hours=24,
                status=JobStatus.PENDING,
                next_run_at=datetime.now(UTC) + timedelta(hours=24),
            )
        ]

    async def run_due_jobs(
        self, *, actor_id: str, now=None, engagement_id: str | None = None
    ) -> list:
        return []


class FakeSchedulerService:
    async def list_jobs(self, engagement_id: str) -> list[ScheduledJobView]:
        return [
            ScheduledJobView(
                source="xero",
                job_id="job-1",
                engagement_id=engagement_id,
                kind="sync",
                interval_hours=24,
                status="pending",
                next_run_at=datetime.now(UTC) + timedelta(hours=24),
                retry_count=0,
                next_attempt_at=None,
                last_error=None,
                last_run_at=None,
            ),
            ScheduledJobView(
                source="retention",
                job_id=None,
                engagement_id=engagement_id,
                kind="retention",
                interval_hours=168,
                status="pending",
                next_run_at=datetime.now(UTC) + timedelta(hours=168),
                retry_count=0,
                next_attempt_at=None,
                last_error=None,
                last_run_at=None,
            ),
        ]

    async def list_runs(self, *, engagement_id: str | None, limit: int) -> list[SchedulerRun]:
        return [
            SchedulerRun(
                id="run-1",
                kind=SchedulerRunKind.XERO_SYNC,
                engagement_id=ENGAGEMENT_ID,
                job_id="job-1",
                status=SchedulerRunStatus.SUCCEEDED,
                detail="sync completed",
                started_at=datetime.now(UTC) - timedelta(minutes=2),
                finished_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        ]

    async def run_due(
        self, *, actor_id: str = "scheduler", now=None, engagement_id: str | None = None
    ) -> SchedulerPassResult:
        return SchedulerPassResult(outcomes=[], retention_run=None)


def _make_client(
    role: EngagementRole = EngagementRole.AUDITOR,
    accounting: FakeAccountingSyncService | None = None,
    scheduler: FakeSchedulerService | None = None,
) -> TestClient:
    app = FastAPI()
    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.include_router(accounting_sync_router)
    app.include_router(scheduler_router)
    app.dependency_overrides[get_accounting_sync_service] = (
        lambda: accounting or FakeAccountingSyncService()
    )
    app.dependency_overrides[get_scheduler_service] = lambda: scheduler or FakeSchedulerService()
    app.dependency_overrides[get_current_db_user] = _fake_db_user
    app.dependency_overrides[get_identity_service] = lambda: FakeIdentityService(role)
    return TestClient(app, raise_server_exceptions=False)


def test_accounting_connection_reports_honest_state_when_unconnected() -> None:
    client = _make_client(accounting=FakeAccountingSyncService(connected=False))
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/quickbooks/connection")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connected"] is False
    assert body["live_sync"] == "not_wired"
    assert body["calls_per_minute"] == 500
    assert body["daily_limit"] is None  # QuickBooks has no daily limit


def test_accounting_connection_reports_sandbox_and_journals_rule() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/quickbooks/connection")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connected"] is True
    assert body["connection"]["is_sandbox"] is True
    assert "never read" in body["journals"]


def test_setup_returns_limits_and_portal_steps() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/quickbooks/setup")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "quickbooks"
    assert body["scopes"] == ["com.intuit.quickbooks.accounting"]
    assert body["limits"]["per_minute_per_realm"] == 500
    assert body["limits"]["report_per_minute_unverified"] == 200
    assert any("developer.intuit.com" in step for step in body["developer_portal_steps"])
    assert any("unverified" in note.lower() for note in body["notes"])
    assert body["redirect_uri"] is None  # unconfigured in tests


def test_setup_myob_scopes_and_rate_limit_signal() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/myob/setup")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scopes"] == [
        "sme-company-file",
        "sme-general-ledger",
        "sme-sale",
        "sme-purchase",
        "sme-contact",
    ]
    assert body["limits"]["per_second_per_api_key"] == 8
    assert any("403" in note for note in body["notes"])


def test_accounting_unknown_provider_is_rejected() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/sage/connection")
    assert response.status_code == 422, response.text


def test_accounting_sync_run_returns_proof() -> None:
    client = _make_client()
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/quickbooks/sync")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["reconciliation"]["balanced"] is True
    assert body["provider"] == "quickbooks"


def test_accounting_jobs_list_shows_sync_job() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/accounting/jobs")
    assert response.status_code == 200, response.text
    jobs = response.json()["jobs"]
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "sync"
    assert jobs[0]["interval_hours"] == 24


def test_scheduler_jobs_list_includes_retention() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/scheduler/jobs")
    assert response.status_code == 200, response.text
    jobs = response.json()["jobs"]
    kinds = {(j["source"], j["kind"]) for j in jobs}
    assert ("xero", "sync") in kinds
    assert ("retention", "retention") in kinds
    retention = [j for j in jobs if j["kind"] == "retention"][0]
    assert retention["interval_hours"] == 168


def test_scheduler_runs_list_shows_history() -> None:
    client = _make_client()
    response = client.get(f"/v1/engagements/{ENGAGEMENT_ID}/scheduler/runs")
    assert response.status_code == 200, response.text
    runs = response.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["kind"] == "xero_sync"
    assert runs[0]["status"] == "succeeded"
    assert runs[0]["detail"] == "sync completed"


def test_scheduler_run_due_returns_pass_result() -> None:
    client = _make_client()
    response = client.post(f"/v1/engagements/{ENGAGEMENT_ID}/scheduler/run-due")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcomes"] == []
    assert body["retention_run"] is None
