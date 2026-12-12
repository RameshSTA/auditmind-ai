"""Service tests for the Xero Sync context — the connect flow, incremental
sync with reconciliation, token rotation, monitoring, digests, jobs, and
webhooks. All collaborators are in-memory fakes; the only real code under
test is the service (plus the real Fernet cipher in its own test)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet

from auditmind_api.shared.errors import ValidationError
from auditmind_api.xero_sync.application.exceptions import (
    XeroBridgeNotWiredError,
    XeroNeedsReconnectError,
    XeroNotConfiguredError,
    XeroTokenCipherMissingError,
    XeroWebhookError,
)
from auditmind_api.xero_sync.application.services import XeroSyncConfig, XeroSyncService
from auditmind_api.xero_sync.domain.entities import (
    ConnectionStatus,
    JobKind,
    JobStatus,
    MonitoringDigest,
    MonitoringRun,
    OAuthState,
    SyncedRecord,
    SyncJob,
    SyncResource,
    SyncRun,
    SyncRunStatus,
    SyncTrigger,
    XeroConnection,
    XeroTier,
    XeroTokenSet,
)
from auditmind_api.xero_sync.domain.ports import (
    NewAnomaly,
    OrganisationInfo,
    PagedResult,
    TokenResponse,
)
from auditmind_api.xero_sync.domain.rate_limits import RateLimitTracker
from auditmind_api.xero_sync.infrastructure.token_cipher import FernetXeroTokenCipher

ENGAGEMENT_ID = "00000000-0000-0000-0000-0000000000e1"
ACTOR_ID = "00000000-0000-0000-0000-0000000000a1"
NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)

CONFIG = XeroSyncConfig(
    client_id="client-id",
    client_secret="client-secret",
    redirect_uri="https://app.example/cb",
    webhook_key="webhook-key",
)


class FakeCipher:
    """Test cipher — reversible without a key (never used in production)."""

    def encrypt(self, plaintext: str) -> str:
        return f"enc:{plaintext}"

    def decrypt(self, ciphertext: str) -> str:
        assert ciphertext.startswith("enc:")
        return ciphertext[4:]


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


class FakeRepository:
    """In-memory XeroSyncRepository."""

    def __init__(self) -> None:
        self.connections: dict[str, XeroConnection] = {}
        self.tokens: dict[str, XeroTokenSet] = {}
        self.oauth_states: dict[str, OAuthState] = {}
        self.sync_runs: dict[str, SyncRun] = {}
        self.records: dict[tuple[str, str, str], SyncedRecord] = {}
        self.monitoring_runs: dict[str, MonitoringRun] = {}
        self.digests: list[MonitoringDigest] = []
        self.jobs: dict[str, SyncJob] = {}

    async def get_connection(self, engagement_id: str) -> XeroConnection | None:
        for connection in self.connections.values():
            if connection.engagement_id == engagement_id:
                return connection
        return None

    async def get_connection_by_tenant(self, tenant_id: str) -> XeroConnection | None:
        for connection in self.connections.values():
            if connection.tenant_id == tenant_id:
                return connection
        return None

    async def upsert_connection(self, connection: XeroConnection) -> XeroConnection:
        existing = await self.get_connection(connection.engagement_id)
        if existing is not None and existing.tenant_id == connection.tenant_id:
            updated = XeroConnection(**{**connection.__dict__, "id": existing.id})
            self.connections[existing.id] = updated
            return updated
        self.connections[connection.id] = connection
        return connection

    async def update_connection(self, connection: XeroConnection) -> XeroConnection:
        self.connections[connection.id] = connection
        return connection

    async def get_tokens(self, connection_id: str) -> XeroTokenSet | None:
        return self.tokens.get(connection_id)

    async def store_tokens(self, tokens: XeroTokenSet) -> None:
        self.tokens[tokens.connection_id] = tokens

    async def delete_tokens(self, connection_id: str) -> None:
        self.tokens.pop(connection_id, None)

    async def create_oauth_state(self, state: OAuthState) -> OAuthState:
        self.oauth_states[state.state] = state
        return state

    async def get_oauth_state(self, state: str) -> OAuthState | None:
        return self.oauth_states.get(state)

    async def mark_oauth_state_used(self, state: str) -> None:
        stored = self.oauth_states.get(state)
        if stored is not None:
            self.oauth_states[state] = OAuthState(**{**stored.__dict__, "used": True})

    async def create_sync_run(self, run: SyncRun) -> SyncRun:
        self.sync_runs[run.id] = run
        return run

    async def update_sync_run(self, run: SyncRun) -> SyncRun:
        self.sync_runs[run.id] = run
        return run

    async def get_sync_run(self, run_id: str) -> SyncRun | None:
        return self.sync_runs.get(run_id)

    async def list_sync_runs(self, *, engagement_id: str, limit: int) -> list[SyncRun]:
        runs = [r for r in self.sync_runs.values() if r.engagement_id == engagement_id]
        runs.sort(key=lambda r: r.started_at or NOW, reverse=True)
        return runs[:limit]

    async def upsert_synced_records(self, records: list[SyncedRecord]) -> list[SyncedRecord]:
        for record in records:
            key = (record.connection_id, record.resource.value, record.xero_id)
            self.records[key] = record
        return records

    async def create_monitoring_run(self, run: MonitoringRun) -> MonitoringRun:
        self.monitoring_runs[run.id] = run
        return run

    async def update_monitoring_run(self, run: MonitoringRun) -> MonitoringRun:
        self.monitoring_runs[run.id] = run
        return run

    async def list_monitoring_runs(self, *, engagement_id: str, limit: int) -> list[MonitoringRun]:
        runs = [r for r in self.monitoring_runs.values() if r.engagement_id == engagement_id]
        runs.sort(key=lambda r: r.started_at or NOW, reverse=True)
        return runs[:limit]

    async def list_monitoring_anomaly_ids_since(
        self, *, engagement_id: str, since: datetime | None
    ) -> list[str]:
        ids: list[str] = []
        for run in self.monitoring_runs.values():
            if run.engagement_id != engagement_id:
                continue
            if since is not None and (run.started_at or NOW) < since:
                continue
            ids.extend(run.new_anomaly_ids)
        return ids

    async def create_digest(self, digest: MonitoringDigest) -> MonitoringDigest:
        self.digests.append(digest)
        return digest

    async def list_digests(self, *, engagement_id: str, limit: int) -> list[MonitoringDigest]:
        digests = [d for d in self.digests if d.engagement_id == engagement_id]
        digests.sort(key=lambda d: d.generated_at or NOW, reverse=True)
        return digests[:limit]

    async def latest_digest(self, engagement_id: str) -> MonitoringDigest | None:
        digests = await self.list_digests(engagement_id=engagement_id, limit=1)
        return digests[0] if digests else None

    async def create_job(self, job: SyncJob) -> SyncJob:
        self.jobs[job.id] = job
        return job

    async def update_job(self, job: SyncJob) -> SyncJob:
        self.jobs[job.id] = job
        return job

    async def list_jobs(self, *, engagement_id: str) -> list[SyncJob]:
        return [j for j in self.jobs.values() if j.engagement_id == engagement_id]

    async def list_due_jobs(
        self, *, now: datetime, engagement_id: str | None = None
    ) -> list[SyncJob]:
        return [
            job
            for job in self.jobs.values()
            if job.is_due(now) and (engagement_id is None or job.engagement_id == engagement_id)
        ]

    async def get_or_create_pending_job(
        self,
        *,
        engagement_id: str,
        connection_id: str | None,
        kind: JobKind,
        now: datetime,
    ) -> SyncJob:
        for job in self.jobs.values():
            if (
                job.engagement_id == engagement_id
                and job.connection_id == connection_id
                and job.kind is kind
                and job.status is JobStatus.PENDING
            ):
                return job
        job = SyncJob(
            id=str(uuid.uuid4()),
            engagement_id=engagement_id,
            connection_id=connection_id,
            kind=kind,
            interval_hours=0,
            status=JobStatus.PENDING,
            next_run_at=now,
        )
        return await self.create_job(job)


class FakeClient:
    """In-memory XeroApiClient with fixture payloads per resource."""

    def __init__(self) -> None:
        self.is_configured = True
        self.calls: list[str] = []
        self.refresh_calls = 0
        self.fail_resource: SyncResource | None = None
        self.refresh_error: str | None = None
        self.connections_payload = [
            {
                "tenantId": "tenant-1",
                "tenantName": "Meridian Supplies",
                "tenantType": "ORGANISATION",
            }
        ]
        self.fixtures: dict[SyncResource, list[dict]] = {
            SyncResource.CONTACTS: [
                {"ContactID": "c-1", "Name": "Meridian Supplies"},
                {"ContactID": "c-2", "Name": "Officeworks"},
            ],
            SyncResource.INVOICES: [
                {
                    "InvoiceID": "inv-new",
                    "InvoiceNumber": "INV-20001",
                    "Type": "ACCREC",
                    "Status": "AUTHORISED",
                    "Date": "2026-11-20",
                    "Total": "1200.00",
                    "CurrencyCode": "AUD",
                    "Contact": {"Name": "Acme Corp"},
                    "UpdatedDateUTC": "/Date(1795132800000)/",
                },
                {
                    "InvoiceID": "inv-old",
                    "InvoiceNumber": "INV-19999",
                    "Type": "ACCREC",
                    "Status": "PAID",
                    "Date": "2026-10-05",
                    "Total": "300.00",
                    "CurrencyCode": "AUD",
                    "Contact": {"Name": "Acme Corp"},
                    "UpdatedDateUTC": "/Date(1791158400000)/",
                },
            ],
            SyncResource.BILLS: [
                {
                    "InvoiceID": "bill-1",
                    "InvoiceNumber": "BILL-77",
                    "Type": "ACCPAY",
                    "Status": "PAID",
                    "Date": "2026-11-10",
                    "Total": "2321.70",
                    "CurrencyCode": "AUD",
                    "Contact": {"Name": "Meridian Supplies"},
                    "UpdatedDateUTC": "/Date(1794268800000)/",
                }
            ],
            SyncResource.ACCOUNTS: [
                {"AccountID": "acc-1", "Code": "200", "Name": "Sales"},
            ],
            SyncResource.BANK_TRANSACTIONS: [
                {
                    "BankTransactionID": "bt-1",
                    "Type": "SPEND",
                    "Status": "RECONCILED",
                    "Date": "2026-11-15",
                    "Total": "500.00",
                    "CurrencyCode": "AUD",
                    "Contact": {"Name": "Officeworks"},
                    "UpdatedDateUTC": "/Date(1794700800000)/",
                }
            ],
        }
        self.trial_balance = {
            "Rows": [
                {
                    "RowType": "Total",
                    "Cells": [
                        {"Value": "Total"},
                        {"Value": "5000.00"},
                        {"Value": "5000.00"},
                    ],
                }
            ]
        }

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        return f"https://login.xero.com/identity/connect/authorize?state={state}"

    async def exchange_code(self, *, code: str, code_verifier: str) -> TokenResponse:
        return TokenResponse(
            access_token="access-1",
            refresh_token="refresh-1",
            expires_in_seconds=1800,
            scope="offline_access accounting.transactions.read",
        )

    async def refresh_access_token(self, *, refresh_token: str) -> TokenResponse:
        self.refresh_calls += 1
        if self.refresh_error is not None:
            from auditmind_api.xero_sync.application.exceptions import XeroApiError

            raise XeroApiError(f"Xero token request failed: {self.refresh_error}")
        return TokenResponse(
            access_token="access-2",
            refresh_token="refresh-2",
            expires_in_seconds=1800,
            scope="",
        )

    async def list_connections(self, *, access_token: str) -> list[dict]:
        return self.connections_payload

    async def get_organisation(
        self,
        *,
        access_token: str,
        tenant_id: str,
        tracker: RateLimitTracker,
        tier: XeroTier,
    ) -> OrganisationInfo:
        return OrganisationInfo(
            tenant_name="Meridian Supplies",
            period_lock_date=date(2026, 10, 31),
            end_of_year_lock_date=date(2026, 6, 30),
            is_demo_company=False,
        )

    async def list_resource(
        self,
        *,
        access_token: str,
        tenant_id: str,
        resource: SyncResource,
        modified_since: str | None,
        page: int,
        tracker: RateLimitTracker,
        tier: XeroTier,
    ) -> PagedResult:
        self.calls.append(resource.value)
        if self.fail_resource is resource:
            from auditmind_api.xero_sync.application.exceptions import XeroApiError

            raise XeroApiError("Xero request failed with HTTP 500.")
        items = self.fixtures.get(resource, [])
        return PagedResult(items=list(items), page=page, page_size=1000)

    async def get_trial_balance(
        self, *, access_token: str, tenant_id: str, tracker: RateLimitTracker, tier: XeroTier
    ) -> dict:
        return self.trial_balance


class FakeSink:
    def __init__(self, already_imported: set[str] | None = None) -> None:
        self.already_imported = already_imported or set()
        self.imported: list[dict] = []

    async def existing_xero_ids(self, *, engagement_id: str, xero_ids: list[str]) -> set[str]:
        return self.already_imported & set(xero_ids)

    async def import_transactions(
        self, *, engagement_id: str, records: list[dict], created_by: str
    ) -> list[str]:
        self.imported.extend(records)
        return [f"txn-{i}" for i in range(len(records))]


class FakeScan:
    def __init__(self, anomalies: list[NewAnomaly] | None = None) -> None:
        self.anomalies = anomalies or []
        self.calls = 0

    async def scan(self, *, engagement_id: str) -> list[NewAnomaly]:
        self.calls += 1
        return list(self.anomalies)


class FakeReader:
    def __init__(self, anomalies: dict[str, NewAnomaly] | None = None) -> None:
        self.anomalies = anomalies or {}

    async def get_anomalies(
        self, *, engagement_id: str, anomaly_ids: list[str]
    ) -> list[NewAnomaly]:
        return [self.anomalies[a] for a in anomaly_ids if a in self.anomalies]


def _anomaly(anomaly_id: str, severity: str, txn_date: date | None = None) -> NewAnomaly:
    return NewAnomaly(
        id=anomaly_id,
        anomaly_type="duplicate_payment",
        severity=severity,
        status="open",
        transaction_id="txn-1",
        transaction_date=txn_date or date(2026, 11, 10),
        detected_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        details={},
    )


def _service(
    repo: FakeRepository | None = None,
    client: FakeClient | None = None,
    sink: FakeSink | None = None,
    scan: FakeScan | None = None,
    reader: FakeReader | None = None,
    config: XeroSyncConfig = CONFIG,
    cipher: object | None = "fake",
) -> tuple[XeroSyncService, FakeRepository, FakeClient, FakeAudit]:
    repo = repo or FakeRepository()
    client = client or FakeClient()
    audit = FakeAudit()
    service = XeroSyncService(
        repository=repo,  # type: ignore[arg-type]
        client=client,  # type: ignore[arg-type]
        token_cipher=FakeCipher() if cipher == "fake" else cipher,  # type: ignore[arg-type]
        transaction_sink=sink or FakeSink(),
        rule_scan=scan or FakeScan(),
        anomaly_reader=reader or FakeReader(),
        audit_recorder=audit,  # type: ignore[arg-type]
        config=config,
    )
    return service, repo, client, audit


async def _connected(
    service: XeroSyncService, repo: FakeRepository, *, access_expires_in: int = 1800
) -> XeroConnection:
    connection = XeroConnection(
        id=str(uuid.uuid4()),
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
        access_token_expires_at=datetime.now(UTC) + timedelta(seconds=access_expires_in),
        refresh_token_expires_at=datetime.now(UTC) + timedelta(days=60),
        daily_calls_used=0,
        daily_calls_date=None,
    )
    connection = await repo.upsert_connection(connection)
    await repo.store_tokens(
        XeroTokenSet(
            connection_id=connection.id,
            access_token_ciphertext="enc:access-1",
            refresh_token_ciphertext="enc:refresh-1",
            access_token_expires_at=connection.access_token_expires_at or NOW,
            refresh_token_expires_at=connection.refresh_token_expires_at or NOW,
        )
    )
    return connection


# --- connect flow -------------------------------------------------------------


async def test_start_connect_refuses_when_unconfigured() -> None:
    unconfigured = XeroSyncConfig(client_id="", client_secret="", redirect_uri="")
    service, _, _, _ = _service(config=unconfigured)
    with pytest.raises(XeroNotConfiguredError):
        await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)


async def test_start_connect_refuses_without_token_cipher() -> None:
    service, _, _, _ = _service(cipher=None)
    with pytest.raises(XeroTokenCipherMissingError):
        await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)


async def test_start_connect_stores_state_and_returns_url() -> None:
    service, repo, _, audit = _service()
    started = await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    assert "login.xero.com" in started.authorization_url
    stored = await repo.get_oauth_state(started.state)
    assert stored is not None
    assert stored.engagement_id == ENGAGEMENT_ID
    assert stored.used is False
    assert audit.events[0]["action"] == "xero.connect_started"


async def test_complete_callback_rejects_unknown_or_expired_state() -> None:
    service, _, _, _ = _service()
    with pytest.raises(ValidationError):
        await service.complete_callback(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            state="nope",
            code="code-1",
            tenant_id=None,
        )


async def test_complete_callback_stores_encrypted_tokens_and_jobs() -> None:
    service, repo, _, _ = _service()
    started = await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    connection = await service.complete_callback(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        state=started.state,
        code="code-1",
        tenant_id="tenant-1",
    )
    assert connection.status is ConnectionStatus.CONNECTED
    assert connection.tenant_name == "Meridian Supplies"
    assert connection.period_lock_date == date(2026, 10, 31)
    tokens = await repo.get_tokens(connection.id)
    assert tokens is not None
    assert tokens.access_token_ciphertext == "enc:access-1"
    assert tokens.refresh_token_ciphertext == "enc:refresh-1"
    jobs = await repo.list_jobs(engagement_id=ENGAGEMENT_ID)
    assert {job.kind for job in jobs} == {JobKind.SYNC, JobKind.DIGEST}
    sync_job = next(j for j in jobs if j.kind is JobKind.SYNC)
    assert sync_job.interval_hours == 24
    # The state is single-use.
    with pytest.raises(ValidationError):
        await service.complete_callback(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            state=started.state,
            code="code-1",
            tenant_id="tenant-1",
        )


async def test_complete_callback_requires_tenant_choice_when_many() -> None:
    service, repo, client, _ = _service()
    client.connections_payload = [
        {"tenantId": "tenant-1", "tenantName": "Org One", "tenantType": "ORGANISATION"},
        {"tenantId": "tenant-2", "tenantName": "Org Two", "tenantType": "ORGANISATION"},
    ]
    started = await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    with pytest.raises(ValidationError, match="multiple organisations"):
        await service.complete_callback(
            engagement_id=ENGAGEMENT_ID,
            actor_id=ACTOR_ID,
            state=started.state,
            code="code-1",
            tenant_id=None,
        )
    # The failed attempt consumed the single-use state — restart the flow.
    started = await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    connection = await service.complete_callback(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        state=started.state,
        code="code-1",
        tenant_id="tenant-2",
    )
    assert connection.tenant_id == "tenant-2"


# --- sync -----------------------------------------------------------------------


async def test_run_sync_proves_itself_and_monitors() -> None:
    sink = FakeSink(already_imported={"inv-old"})
    scan = FakeScan(anomalies=[_anomaly("anom-1", "high")])
    service, repo, client, _ = _service(sink=sink, scan=scan)
    await _connected(service, repo)
    run = await service.run_sync(
        engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, trigger=SyncTrigger.MANUAL
    )
    assert run.status is SyncRunStatus.SUCCEEDED
    assert run.reconciliation is not None
    assert run.reconciliation.balanced is True
    assert run.reconciliation.trial_balance_balanced is True
    assert run.reconciliation.per_resource["invoices"]["xero_count"] == 2
    assert run.reconciliation.per_resource["invoices"]["imported_transactions"] == 1
    assert run.reconciliation.per_resource["invoices"]["skipped_already_imported"] == 1
    # Bills + bank transaction also imported; contacts/accounts stored only.
    assert len(sink.imported) == 3
    assert client.refresh_calls == 0  # token was fresh
    assert scan.calls == 1  # monitoring ran automatically after the sync
    monitoring = await repo.list_monitoring_runs(engagement_id=ENGAGEMENT_ID, limit=5)
    assert len(monitoring) == 1
    assert monitoring[0].new_anomaly_ids == ["anom-1"]
    assert monitoring[0].cost_of_waiting["anom-1"]["cost_of_waiting_usd"] == "9900"
    updated = await repo.get_connection(ENGAGEMENT_ID)
    assert updated is not None
    assert updated.last_synced_at is not None
    assert updated.resource_watermarks["invoices"] == "2026-11-20T00:00:00Z"
    # 2 contacts + 2 invoices + 1 bill + 1 account + 1 bank txn + trial balance
    assert len(repo.records) == 8


async def test_run_sync_refreshes_an_expiring_token() -> None:
    service, repo, client, _ = _service()
    await _connected(service, repo, access_expires_in=60)
    await service.run_sync(
        engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, trigger=SyncTrigger.MANUAL
    )
    assert client.refresh_calls == 1
    connection = await repo.get_connection(ENGAGEMENT_ID)
    assert connection is not None
    tokens = await repo.get_tokens(connection.id)
    assert tokens is not None
    assert tokens.access_token_ciphertext == "enc:access-2"
    assert tokens.refresh_token_ciphertext == "enc:refresh-2"


async def test_run_sync_with_dead_refresh_token_needs_reconnect() -> None:
    service, repo, client, _ = _service()
    client.refresh_error = "invalid_grant"
    await _connected(service, repo, access_expires_in=0)
    with pytest.raises(XeroNeedsReconnectError):
        await service.run_sync(
            engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, trigger=SyncTrigger.MANUAL
        )
    assert await repo.get_tokens((await repo.get_connection(ENGAGEMENT_ID)).id) is None
    connection = await repo.get_connection(ENGAGEMENT_ID)
    assert connection is not None
    assert connection.status is ConnectionStatus.NEEDS_RECONNECT


async def test_run_sync_partial_when_one_resource_fails() -> None:
    service, repo, client, _ = _service()
    client.fail_resource = SyncResource.ACCOUNTS
    await _connected(service, repo)
    run = await service.run_sync(
        engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, trigger=SyncTrigger.MANUAL
    )
    assert run.status is SyncRunStatus.PARTIAL
    accounts = next(r for r in run.resource_results if r.resource is SyncResource.ACCOUNTS)
    assert accounts.error is not None
    assert run.reconciliation is not None
    assert run.reconciliation.balanced is False


async def test_run_sync_refuses_when_already_running() -> None:
    service, repo, _, _ = _service()
    connection = await _connected(service, repo)
    await repo.create_sync_run(
        SyncRun(
            id=str(uuid.uuid4()),
            engagement_id=ENGAGEMENT_ID,
            connection_id=connection.id,
            trigger=SyncTrigger.MANUAL,
            status=SyncRunStatus.RUNNING,
            started_at=datetime.now(UTC),
        )
    )
    with pytest.raises(ValidationError, match="already running"):
        await service.run_sync(
            engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, trigger=SyncTrigger.MANUAL
        )


async def test_run_sync_fails_closed_without_bridges() -> None:
    service, repo, _, _ = _service()
    service._transaction_sink = None  # noqa: SLF001 — test-only wiring
    await _connected(service, repo)
    with pytest.raises(XeroBridgeNotWiredError):
        await service.run_sync(
            engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, trigger=SyncTrigger.MANUAL
        )


# --- disconnect / tier ------------------------------------------------------------


async def test_disconnect_deletes_tokens_and_disables_jobs() -> None:
    service, repo, _, _ = _service()
    started = await service.start_connect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    connection = await service.complete_callback(
        engagement_id=ENGAGEMENT_ID,
        actor_id=ACTOR_ID,
        state=started.state,
        code="code-1",
        tenant_id="tenant-1",
    )
    assert await repo.get_tokens(connection.id) is not None
    disconnected = await service.disconnect(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    assert disconnected.status is ConnectionStatus.DISCONNECTED
    assert await repo.get_tokens(connection.id) is None
    jobs = await repo.list_jobs(engagement_id=ENGAGEMENT_ID)
    assert all(job.status is JobStatus.DISABLED for job in jobs)


async def test_set_tier_updates_the_declared_tier() -> None:
    service, repo, _, _ = _service()
    await _connected(service, repo)
    updated = await service.set_tier(
        engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID, tier=XeroTier.STANDARD
    )
    assert updated.tier is XeroTier.STANDARD
    view = await service.connection_status(ENGAGEMENT_ID)
    assert view.daily_limit == 5000


# --- monitoring queue + digest ------------------------------------------------------


async def test_exception_queue_ranks_and_drops_triaged() -> None:
    anomalies = {
        "anom-high": _anomaly("anom-high", "high"),
        "anom-crit": _anomaly("anom-crit", "critical"),
        "anom-low": _anomaly("anom-low", "low"),
        "anom-done": NewAnomaly(
            **{**_anomaly("anom-done", "medium").__dict__, "status": "false_positive"}
        ),
    }
    reader = FakeReader(anomalies)
    service, repo, _, _ = _service(reader=reader)
    connection = await _connected(service, repo)
    await repo.create_monitoring_run(
        MonitoringRun(
            id=str(uuid.uuid4()),
            engagement_id=ENGAGEMENT_ID,
            connection_id=connection.id,
            sync_run_id=None,
            status=SyncRunStatus.SUCCEEDED,
            new_anomaly_ids=["anom-high", "anom-crit", "anom-low", "anom-done"],
            cost_of_waiting={
                a: {"months_undetected": 1, "cost_of_waiting_usd": "9900"} for a in anomalies
            },
            started_at=datetime.now(UTC),
        )
    )
    queue = await service.exception_queue(ENGAGEMENT_ID)
    assert [item["anomaly_id"] for item in queue] == [
        "anom-crit",
        "anom-high",
        "anom-low",
    ]
    assert queue[0]["cost_of_waiting"]["cost_of_waiting_usd"] == "9900"


async def test_benchmark_measures_open_alerts_against_the_acfe_median() -> None:
    """The ACFE benchmarking view (Wave 8): the service reads the exception
    queue (no Xero connection needed for a read) and measures this
    engagement's open alerts against the published ACFE figures."""
    anomalies = {
        "anom-high": _anomaly("anom-high", "high"),
        "anom-crit": _anomaly("anom-crit", "critical"),
    }
    reader = FakeReader(anomalies)
    service, repo, _, _ = _service(reader=reader)
    connection = await _connected(service, repo)
    await repo.create_monitoring_run(
        MonitoringRun(
            id=str(uuid.uuid4()),
            engagement_id=ENGAGEMENT_ID,
            connection_id=connection.id,
            sync_run_id=None,
            status=SyncRunStatus.SUCCEEDED,
            new_anomaly_ids=["anom-high", "anom-crit"],
            cost_of_waiting={
                a: {"months_undetected": 1, "cost_of_waiting_usd": "9900"} for a in anomalies
            },
            started_at=datetime.now(UTC),
        )
    )
    view = await service.benchmark(
        engagement_id=ENGAGEMENT_ID,
        industry="construction",
        size_band="under_100",
        annual_revenue_usd=Decimal("2000000"),
    )
    assert view["open_alerts"] == 2
    assert view["open_alerts_by_severity"] == {"critical": 1, "high": 1}
    assert view["total_cost_of_waiting_usd"] == "19800"
    assert view["median_loss_usd"] == "141000"
    assert view["revenue_at_risk_usd"] == "100000.00"
    assert view["industry"] == "construction"
    assert "survey of investigated cases, not a population sample" in str(view["caveat"])


async def test_generate_digest_caps_and_counts_overflow() -> None:
    anomalies = {f"anom-{i:02d}": _anomaly(f"anom-{i:02d}", "medium") for i in range(30)}
    reader = FakeReader(anomalies)
    service, repo, _, _ = _service(reader=reader)
    connection = await _connected(service, repo)
    await repo.create_monitoring_run(
        MonitoringRun(
            id=str(uuid.uuid4()),
            engagement_id=ENGAGEMENT_ID,
            connection_id=connection.id,
            sync_run_id=None,
            status=SyncRunStatus.SUCCEEDED,
            new_anomaly_ids=list(anomalies),
            cost_of_waiting={},
            started_at=datetime.now(UTC),
        )
    )
    digest = await service.generate_digest(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    assert digest.total_open == 30
    assert len(digest.items) == 25
    assert digest.overflow_count == 5
    # A second digest sees nothing new.
    second = await service.generate_digest(engagement_id=ENGAGEMENT_ID, actor_id=ACTOR_ID)
    assert second.total_open == 0


# --- jobs + webhooks -----------------------------------------------------------------


async def test_run_due_jobs_executes_and_reschedules() -> None:
    service, repo, _, _ = _service()
    connection = await _connected(service, repo)
    job = await repo.create_job(
        SyncJob(
            id=str(uuid.uuid4()),
            engagement_id=ENGAGEMENT_ID,
            connection_id=connection.id,
            kind=JobKind.SYNC,
            interval_hours=24,
            status=JobStatus.PENDING,
            next_run_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    outcomes = await service.run_due_jobs(actor_id=ACTOR_ID)
    assert len(outcomes) == 1
    assert outcomes[0].status is JobStatus.SUCCEEDED
    updated = repo.jobs[job.id]
    assert updated.status is JobStatus.PENDING
    assert updated.next_run_at is not None
    assert updated.next_run_at > datetime.now(UTC)


async def test_run_due_jobs_retries_then_fails() -> None:
    service, repo, client, audit = _service()
    # A failing *job* (not a partial sync): make the sync itself raise by
    # deleting the tokens after connecting.
    connection = await _connected(service, repo)
    await repo.delete_tokens(connection.id)
    job = await repo.create_job(
        SyncJob(
            id=str(uuid.uuid4()),
            engagement_id=ENGAGEMENT_ID,
            connection_id=connection.id,
            kind=JobKind.SYNC,
            interval_hours=0,
            status=JobStatus.PENDING,
            next_run_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    # Advance the clock past each backoff window (2, 4, 8, 16, 32 min).
    for attempt in range(5):
        outcomes = await service.run_due_jobs(
            actor_id=ACTOR_ID,
            now=datetime.now(UTC) + timedelta(minutes=70 * attempt),
        )
        assert len(outcomes) == 1
    updated = repo.jobs[job.id]
    assert updated.status is JobStatus.FAILED
    assert updated.retry_count == 5
    assert any(event["action"] == "xero.job_failed" for event in audit.events)


async def test_webhook_enqueues_one_sync_job_per_tenant() -> None:
    service, repo, _, _ = _service()
    await _connected(service, repo)
    with pytest.raises(XeroWebhookError):
        await service.handle_webhook(tenant_id="unknown-tenant")
    job = await service.handle_webhook(tenant_id="tenant-1")
    assert job.kind is JobKind.SYNC
    again = await service.handle_webhook(tenant_id="tenant-1")
    assert again.id == job.id  # a burst collapses into one pending job
    assert service.verify_webhook(payload=b"{}", signature="bad") is False


# --- real Fernet cipher -----------------------------------------------------------------


def test_fernet_token_cipher_round_trips() -> None:
    key = Fernet.generate_key().decode()
    cipher = FernetXeroTokenCipher(key)
    assert cipher.decrypt(cipher.encrypt("refresh-token-abc")) == "refresh-token-abc"
    from auditmind_api.shared.errors import ValidationError

    with pytest.raises(ValidationError):
        FernetXeroTokenCipher("")
    with pytest.raises(ValidationError):
        FernetXeroTokenCipher("not-a-fernet-key")
    with pytest.raises(ValidationError):
        cipher.decrypt("not-ciphertext")
