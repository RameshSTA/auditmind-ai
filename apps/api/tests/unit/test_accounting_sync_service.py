"""Service tests for the Accounting Sync context — the sync + monitoring
orchestration, the reconciliation proof on a real (fake-client) run, and
the scheduled-job retry/backoff/terminal-failure rules. The HTTP layer is
faked; the clients are covered in ``test_accounting_sync_client.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from auditmind_api.accounting_sync.application.exceptions import (
    AccountingApiError,
    AccountingNotConfiguredError,
)
from auditmind_api.accounting_sync.application.services import (
    AccountingSyncService,
    ProviderConfig,
)
from auditmind_api.accounting_sync.domain.entities import (
    AccountingConnection,
    AccountingTokenSet,
    ConnectionStatus,
    JobKind,
    JobStatus,
    MonitoringDigest,
    MonitoringRun,
    OAuthState,
    Provider,
    SyncedRecord,
    SyncJob,
    SyncResource,
    SyncRun,
    SyncTrigger,
)
from auditmind_api.accounting_sync.domain.ports import PagedResult, TokenResponse
from auditmind_api.accounting_sync.domain.rate_limits import RateLimitTracker

NOW = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
ENGAGEMENT_ID = "00000000-0000-0000-0000-0000000000e1"
ACTOR_ID = "00000000-0000-0000-0000-0000000000a2"


class FakeAudit:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []

    async def record(self, **kwargs: Any) -> None:
        self.records.append(dict(kwargs))


class FakeCipher:
    def encrypt(self, plaintext: str) -> str:
        return f"enc:{plaintext}"

    def decrypt(self, ciphertext: str) -> str:
        return ciphertext.removeprefix("enc:")


class FakeClient:
    """Returns fixture payloads per resource; ``fail_with`` makes every
    data call raise (the job-retry test)."""

    provider = Provider.QUICKBOOKS

    def __init__(self) -> None:
        self.fail_with: Exception | None = None
        self.calls: list[str] = []

    @property
    def is_configured(self) -> bool:
        return True

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        return f"https://example.invalid/auth?state={state}"

    async def exchange_code(self, *, code: str, code_verifier: str) -> TokenResponse:
        return TokenResponse(
            access_token="at-new",
            refresh_token="rt-new",
            expires_in_seconds=3600,
            refresh_expires_in_seconds=None,
            scope="com.intuit.quickbooks.accounting",
        )

    async def refresh_access_token(self, *, refresh_token: str) -> TokenResponse:
        if self.fail_with is not None:
            raise self.fail_with
        return TokenResponse(
            access_token="at-refreshed",
            refresh_token="rt-refreshed",
            expires_in_seconds=3600,
            refresh_expires_in_seconds=None,
            scope="",
        )

    def _items(self, resource: SyncResource) -> list[dict[str, Any]]:
        if resource is SyncResource.CONTACTS:
            return [
                {
                    "Id": "c1",
                    "DisplayName": "Meridian Supplies",
                    "MetaData": {"LastUpdatedTime": "2026-12-01T00:00:00Z"},
                },
            ]
        if resource is SyncResource.ACCOUNTS:
            return [{"Id": "a1", "Name": "Bank", "MetaData": {}}]
        if resource is SyncResource.INVOICES:
            return [
                {
                    "Id": "i1",
                    "TotalAmt": "110.00",
                    "TxnDate": "2026-11-02",
                    "CustomerRef": {"value": "c1", "name": "Meridian Supplies"},
                    "DocNumber": "INV-10456",
                    "MetaData": {"LastUpdatedTime": "2026-12-01T00:00:00Z"},
                }
            ]
        if resource is SyncResource.BILLS:
            return [
                {
                    "Id": "b1",
                    "TotalAmt": "250.00",
                    "TxnDate": "2026-11-02",
                    "VendorRef": {"value": "c1", "name": "Meridian Supplies"},
                    "DocNumber": "BILL-1",
                    "MetaData": {"LastUpdatedTime": "2026-12-01T00:00:00Z"},
                }
            ]
        if resource is SyncResource.BANK_TRANSACTIONS:
            return [
                {
                    "Id": "p1",
                    "TotalAmt": "99.00",
                    "TxnDate": "2026-11-02",
                    "EntityRef": {"value": "c1", "name": "Meridian Supplies"},
                    "MetaData": {"LastUpdatedTime": "2026-12-01T00:00:00Z"},
                }
            ]
        return []

    async def list_resource(
        self,
        *,
        access_token: str,
        tenant_id: str,
        resource: SyncResource,
        modified_since: str | None,
        page: int,
        tracker: RateLimitTracker,
    ) -> PagedResult:
        self.calls.append(resource.value)
        if self.fail_with is not None:
            raise self.fail_with
        items = self._items(resource)
        return PagedResult(items=items, page=page, page_size=len(items) + 1)

    async def get_trial_balance(
        self,
        *,
        access_token: str,
        tenant_id: str,
        tracker: RateLimitTracker,
    ) -> dict[str, Any]:
        self.calls.append("trial_balance")
        if self.fail_with is not None:
            raise self.fail_with
        # Deliberately UNBALANCED: debits 1000.00, credits 999.00.
        return {
            "Rows": {
                "Row": [
                    {
                        "ColData": [
                            {"value": "Total"},
                            {"value": "1000.00"},
                            {"value": "999.00"},
                        ]
                    }
                ]
            }
        }


class FakeSink:
    def __init__(self) -> None:
        self.imported: list[dict[str, Any]] = []

    async def existing_provider_ids(
        self, *, engagement_id: str, provider: Provider, provider_ids: list[str]
    ) -> set[str]:
        return set()

    async def import_transactions(
        self, *, engagement_id: str, records: list[dict[str, Any]], created_by: str
    ) -> list[str]:
        self.imported.extend(records)
        return [f"txn-{i}" for i in range(len(records))]


class FakeScan:
    async def scan(self, *, engagement_id: str) -> list[Any]:
        return []


class FakeReader:
    async def get_anomalies(self, *, engagement_id: str, anomaly_ids: list[str]) -> list[Any]:
        return []


class FakeRepo:
    """In-memory stand-in for the repository protocol (only the methods
    the service exercises in these tests)."""

    def __init__(self) -> None:
        self.connections: dict[str, AccountingConnection] = {}
        self.tokens: dict[str, AccountingTokenSet] = {}
        self.runs: dict[str, SyncRun] = {}
        self.records: list[SyncedRecord] = []
        self.monitoring_runs: dict[str, MonitoringRun] = {}
        self.digests: list[MonitoringDigest] = []
        self.jobs: dict[str, SyncJob] = {}
        self.states: dict[str, OAuthState] = {}

    async def get_connection(
        self, engagement_id: str, provider: Provider
    ) -> AccountingConnection | None:
        for c in self.connections.values():
            if c.engagement_id == engagement_id and c.provider is provider:
                return c
        return None

    async def get_connection_by_tenant(
        self, tenant_id: str, provider: Provider
    ) -> AccountingConnection | None:
        return None

    async def upsert_connection(self, connection: AccountingConnection) -> AccountingConnection:
        self.connections[connection.id] = connection
        return connection

    async def update_connection(self, connection: AccountingConnection) -> AccountingConnection:
        self.connections[connection.id] = connection
        return connection

    async def get_tokens(self, connection_id: str) -> AccountingTokenSet | None:
        return self.tokens.get(connection_id)

    async def store_tokens(self, tokens: AccountingTokenSet) -> None:
        self.tokens[tokens.connection_id] = tokens

    async def delete_tokens(self, connection_id: str) -> None:
        self.tokens.pop(connection_id, None)

    async def create_oauth_state(self, state: OAuthState) -> OAuthState:
        self.states[state.state] = state
        return state

    async def get_oauth_state(self, state: str) -> OAuthState | None:
        return self.states.get(state)

    async def mark_oauth_state_used(self, state: str) -> None:
        stored = self.states.get(state)
        if stored is not None:
            self.states[state] = OAuthState(**{**stored.__dict__, "used": True})

    async def create_sync_run(self, run: SyncRun) -> SyncRun:
        self.runs[run.id] = run
        return run

    async def update_sync_run(self, run: SyncRun) -> SyncRun:
        self.runs[run.id] = run
        return run

    async def get_sync_run(self, run_id: str) -> SyncRun | None:
        return self.runs.get(run_id)

    async def list_sync_runs(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[SyncRun]:
        return [
            r
            for r in self.runs.values()
            if r.engagement_id == engagement_id and r.provider is provider
        ][:limit]

    async def upsert_synced_records(self, records: list[SyncedRecord]) -> list[SyncedRecord]:
        self.records.extend(records)
        return records

    async def create_monitoring_run(self, run: MonitoringRun) -> MonitoringRun:
        self.monitoring_runs[run.id] = run
        return run

    async def update_monitoring_run(self, run: MonitoringRun) -> MonitoringRun:
        self.monitoring_runs[run.id] = run
        return run

    async def list_monitoring_runs(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringRun]:
        return [
            r
            for r in self.monitoring_runs.values()
            if r.engagement_id == engagement_id and r.provider is provider
        ][:limit]

    async def list_monitoring_anomaly_ids_since(
        self, *, engagement_id: str, provider: Provider, since: datetime | None
    ) -> list[str]:
        return []

    async def create_digest(self, digest: MonitoringDigest) -> MonitoringDigest:
        self.digests.append(digest)
        return digest

    async def list_digests(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringDigest]:
        return self.digests[:limit]

    async def latest_digest(
        self, engagement_id: str, provider: Provider
    ) -> MonitoringDigest | None:
        return self.digests[-1] if self.digests else None

    async def create_job(self, job: SyncJob) -> SyncJob:
        self.jobs[job.id] = job
        return job

    async def update_job(self, job: SyncJob) -> SyncJob:
        self.jobs[job.id] = job
        return job

    async def list_jobs(
        self, *, engagement_id: str, provider: Provider | None = None
    ) -> list[SyncJob]:
        return [
            j
            for j in self.jobs.values()
            if j.engagement_id == engagement_id and (provider is None or j.provider is provider)
        ]

    async def list_due_jobs(
        self, *, now: datetime, engagement_id: str | None = None
    ) -> list[SyncJob]:
        due = []
        for job in self.jobs.values():
            if job.status is not JobStatus.PENDING:
                continue
            if engagement_id is not None and job.engagement_id != engagement_id:
                continue
            due_at = job.next_attempt_at or job.next_run_at
            if due_at is not None and due_at <= now:
                due.append(job)
        return due

    async def get_or_create_pending_job(
        self,
        *,
        engagement_id: str,
        provider: Provider,
        connection_id: str | None,
        kind: JobKind,
        now: datetime,
    ) -> SyncJob:
        for job in self.jobs.values():
            if (
                job.engagement_id == engagement_id
                and job.provider is provider
                and job.kind is kind
                and job.status is JobStatus.PENDING
            ):
                return job
        job = SyncJob(
            id="job-new",
            engagement_id=engagement_id,
            provider=provider,
            connection_id=connection_id,
            kind=kind,
            interval_hours=0,
            status=JobStatus.PENDING,
            next_run_at=now,
        )
        self.jobs[job.id] = job
        return job


def _connection() -> AccountingConnection:
    return AccountingConnection(
        id="conn-1",
        engagement_id=ENGAGEMENT_ID,
        provider=Provider.QUICKBOOKS,
        tenant_id="realm-1",
        tenant_name="realm-1",
        scopes=("com.intuit.quickbooks.accounting",),
        status=ConnectionStatus.CONNECTED,
        is_demo_company=True,
        is_sandbox=True,
        access_token_expires_at=NOW + timedelta(hours=1),
        refresh_token_expires_at=NOW + timedelta(days=90),
        calls_used=0,
        calls_date=NOW.date(),
    )


def _service(
    repo: FakeRepo, client: FakeClient, *, configured: bool = True
) -> AccountingSyncService:
    config = ProviderConfig(
        client_id="qb-client" if configured else "",
        client_secret="<redacted>" if configured else "",
        redirect_uri="https://app.example/cb" if configured else "",
        use_sandbox=True,
    )
    return AccountingSyncService(
        repository=repo,  # type: ignore[arg-type]
        clients={Provider.QUICKBOOKS: client, Provider.MYOB: client},  # type: ignore[dict-item]
        token_ciphers={Provider.QUICKBOOKS: FakeCipher(), Provider.MYOB: None},  # type: ignore[dict-item]
        transaction_sink=FakeSink(),
        rule_scan=FakeScan(),  # type: ignore[arg-type]
        anomaly_reader=FakeReader(),  # type: ignore[arg-type]
        audit_recorder=FakeAudit(),  # type: ignore[arg-type]
        configs={Provider.QUICKBOOKS: config, Provider.MYOB: config},
    )


async def test_sync_with_unbalanced_trial_balance_fails_the_proof() -> None:
    repo = FakeRepo()
    repo.connections["conn-1"] = _connection()
    repo.tokens["conn-1"] = AccountingTokenSet(
        connection_id="conn-1",
        access_token_ciphertext="enc:at-1",
        refresh_token_ciphertext="enc:rt-1",
        access_token_expires_at=NOW + timedelta(hours=1),
        refresh_token_expires_at=NOW + timedelta(days=90),
    )
    service = _service(repo, FakeClient())
    run = await service.run_sync(
        engagement_id=ENGAGEMENT_ID,
        provider=Provider.QUICKBOOKS,
        actor_id=ACTOR_ID,
        trigger=SyncTrigger.MANUAL,
    )
    assert run.reconciliation is not None
    assert run.reconciliation.trial_balance_total_debit == Decimal("1000.00")
    assert run.reconciliation.trial_balance_total_credit == Decimal("999.00")
    assert run.reconciliation.trial_balance_balanced is False
    # The proof fails — the run is recorded, not hidden.
    assert run.reconciliation.balanced is False
    # ...but the counts all tied back, so the run itself is not a failure:
    # the imbalance is evidence for a reviewer, not a crash.
    assert run.status.value == "succeeded"
    per_resource = run.reconciliation.per_resource
    assert per_resource["invoices"]["provider_count"] == 1
    assert per_resource["invoices"]["stored_count"] == 1
    assert per_resource["invoices"]["imported_transactions"] == 1


async def test_start_connect_refuses_when_provider_not_configured() -> None:
    repo = FakeRepo()
    service = _service(repo, FakeClient(), configured=False)
    with pytest.raises(AccountingNotConfiguredError):
        await service.start_connect(
            engagement_id=ENGAGEMENT_ID,
            provider=Provider.QUICKBOOKS,
            actor_id=ACTOR_ID,
        )


async def test_run_due_jobs_retries_with_backoff_then_fails_terminally() -> None:
    repo = FakeRepo()
    # Expired access token (relative to the *real* clock — the service
    # reads utcnow(), not the test's NOW), so the sync must refresh first —
    # and the refresh fails, so run_sync raises (rather than recording a
    # partial run) and the job-retry path is exercised.
    real_now = datetime.now(UTC)
    connection = AccountingConnection(
        **{
            **_connection().__dict__,
            "access_token_expires_at": real_now - timedelta(hours=1),
        }
    )
    repo.connections["conn-1"] = connection
    repo.tokens["conn-1"] = AccountingTokenSet(
        connection_id="conn-1",
        access_token_ciphertext="enc:at-1",
        refresh_token_ciphertext="enc:rt-1",
        access_token_expires_at=real_now - timedelta(hours=1),
        refresh_token_expires_at=real_now + timedelta(days=90),
    )
    job = SyncJob(
        id="job-1",
        engagement_id=ENGAGEMENT_ID,
        provider=Provider.QUICKBOOKS,
        connection_id="conn-1",
        kind=JobKind.SYNC,
        interval_hours=24,
        status=JobStatus.PENDING,
        next_run_at=NOW - timedelta(minutes=1),
    )
    repo.jobs["job-1"] = job
    client = FakeClient()
    client.fail_with = AccountingApiError("QuickBooks request failed.")
    service = _service(repo, client)

    outcomes = await service.run_due_jobs(actor_id=ACTOR_ID, now=NOW)
    assert len(outcomes) == 1
    assert outcomes[0].status is JobStatus.PENDING  # retry scheduled, not failed
    updated = repo.jobs["job-1"]
    assert updated.retry_count == 1
    assert updated.next_attempt_at == NOW + timedelta(minutes=2)  # 2^1 minutes
    assert updated.last_error is not None

    # Four more failures: the fifth failure is terminal (FAILED + audit).
    for attempt in range(2, 6):
        due_at = updated.next_attempt_at or NOW
        outcomes = await service.run_due_jobs(actor_id=ACTOR_ID, now=due_at)
        updated = repo.jobs["job-1"]
        if attempt < 5:
            assert updated.status is JobStatus.PENDING
        else:
            assert updated.status is JobStatus.FAILED
            assert updated.retry_count == 5
            assert outcomes[0].status is JobStatus.FAILED
