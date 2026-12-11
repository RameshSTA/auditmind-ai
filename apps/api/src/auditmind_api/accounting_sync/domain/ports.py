"""Ports — the boundary the application service talks to.

The provider HTTP clients, the token cipher, the repository, and the two
bridges into the Risk context are all protocols: the service never knows
which implementation is wired. The Risk bridges follow the same rule every
other context follows — a context that needs another context's data defines
its own minimal port instead of importing that context. Their
implementations live in the composition root
(``auditmind_api.composition.accounting_risk_bridges``), not in this
context's application or infrastructure layers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from auditmind_api.accounting_sync.domain.entities import (
    AccountingConnection,
    AccountingTokenSet,
    JobKind,
    MonitoringDigest,
    MonitoringRun,
    OAuthState,
    Provider,
    SyncedRecord,
    SyncJob,
    SyncResource,
    SyncRun,
)
from auditmind_api.accounting_sync.domain.rate_limits import RateLimitTracker


@dataclass(frozen=True)
class TokenResponse:
    """A token endpoint response, plaintext only in memory — the service
    encrypts it into an :class:`AccountingTokenSet` before anything is
    persisted."""

    access_token: str
    refresh_token: str
    expires_in_seconds: int
    refresh_expires_in_seconds: int | None
    scope: str


@dataclass(frozen=True)
class PagedResult:
    items: list[dict[str, Any]]
    page: int
    page_size: int

    @property
    def has_more(self) -> bool:
        return len(self.items) >= self.page_size


@dataclass(frozen=True)
class NewAnomaly:
    """One anomaly the rule engine newly raised — the monitoring run's input.
    ``transaction_date`` feeds the cost-of-waiting figure."""

    id: str
    anomaly_type: str
    severity: str
    status: str
    transaction_id: str | None
    transaction_date: date | None
    detected_at: datetime
    details: dict[str, Any]


class AccountingApiClient(Protocol):
    """The provider HTTP surface this context needs, for one provider.
    Rate limiting, throttle retry, and pagination live in the
    implementation; the service only ever asks for "this resource, since
    this watermark". The client only ever issues GETs against its allowlist
    — no method builds a journals URL, a batch URL, or any write call."""

    provider: Provider

    @property
    def is_configured(self) -> bool: ...

    def authorization_url(self, *, state: str, code_challenge: str) -> str: ...

    async def exchange_code(self, *, code: str, code_verifier: str) -> TokenResponse: ...

    async def refresh_access_token(self, *, refresh_token: str) -> TokenResponse: ...

    async def list_resource(
        self,
        *,
        access_token: str,
        tenant_id: str,
        resource: SyncResource,
        modified_since: str | None,
        page: int,
        tracker: RateLimitTracker,
    ) -> PagedResult: ...

    async def get_trial_balance(
        self, *, access_token: str, tenant_id: str, tracker: RateLimitTracker
    ) -> dict[str, Any] | list[dict[str, Any]]: ...


class TokenCipher(Protocol):
    """Encrypts token material at rest. The service refuses to connect at all
    when no cipher is wired — a token must never be stored in the clear
    because a key was forgotten (same rule as TOTP enrolment)."""

    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


class AccountingSyncRepository(Protocol):
    """Persistence for this context's own tables."""

    async def get_connection(
        self, engagement_id: str, provider: Provider
    ) -> AccountingConnection | None: ...

    async def get_connection_by_tenant(
        self, tenant_id: str, provider: Provider
    ) -> AccountingConnection | None: ...

    async def upsert_connection(self, connection: AccountingConnection) -> AccountingConnection: ...

    async def update_connection(self, connection: AccountingConnection) -> AccountingConnection: ...

    async def get_tokens(self, connection_id: str) -> AccountingTokenSet | None: ...

    async def store_tokens(self, tokens: AccountingTokenSet) -> None: ...

    async def delete_tokens(self, connection_id: str) -> None: ...

    async def create_oauth_state(self, state: OAuthState) -> OAuthState: ...

    async def get_oauth_state(self, state: str) -> OAuthState | None: ...

    async def mark_oauth_state_used(self, state: str) -> None: ...

    async def create_sync_run(self, run: SyncRun) -> SyncRun: ...

    async def update_sync_run(self, run: SyncRun) -> SyncRun: ...

    async def get_sync_run(self, run_id: str) -> SyncRun | None: ...

    async def list_sync_runs(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[SyncRun]: ...

    async def upsert_synced_records(self, records: list[SyncedRecord]) -> list[SyncedRecord]: ...

    async def create_monitoring_run(self, run: MonitoringRun) -> MonitoringRun: ...

    async def update_monitoring_run(self, run: MonitoringRun) -> MonitoringRun: ...

    async def list_monitoring_runs(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringRun]: ...

    async def list_monitoring_anomaly_ids_since(
        self, *, engagement_id: str, provider: Provider, since: datetime | None
    ) -> list[str]: ...

    async def create_digest(self, digest: MonitoringDigest) -> MonitoringDigest: ...

    async def list_digests(
        self, *, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringDigest]: ...

    async def latest_digest(
        self, engagement_id: str, provider: Provider
    ) -> MonitoringDigest | None: ...

    async def create_job(self, job: SyncJob) -> SyncJob: ...

    async def update_job(self, job: SyncJob) -> SyncJob: ...

    async def list_jobs(
        self, *, engagement_id: str, provider: Provider | None = None
    ) -> list[SyncJob]: ...

    async def list_due_jobs(
        self, *, now: datetime, engagement_id: str | None = None
    ) -> list[SyncJob]: ...

    async def get_or_create_pending_job(
        self,
        *,
        engagement_id: str,
        provider: Provider,
        connection_id: str | None,
        kind: JobKind,
        now: datetime,
    ) -> SyncJob: ...


class TransactionSink(Protocol):
    """The bridge into Risk's transaction store: which provider ids are
    already imported (so an incremental sync never double-imports), and the
    DQ-checked bulk import itself. Implemented by the composition root via
    ``RiskService.import_transactions`` — the DQ report and the audit record
    that import produces are Risk's, not this context's re-implementation."""

    async def existing_provider_ids(
        self, *, engagement_id: str, provider: Provider, provider_ids: list[str]
    ) -> set[str]: ...

    async def import_transactions(
        self,
        *,
        engagement_id: str,
        records: list[dict[str, Any]],
        created_by: str,
    ) -> list[str]: ...


class RuleScanPort(Protocol):
    """Runs the rule engine over the engagement's current transactions and
    returns the anomalies it newly raised (the engine itself dedupes against
    still-open anomalies). Implemented by the composition root via
    ``RiskService.scan_for_anomalies``."""

    async def scan(self, *, engagement_id: str) -> list[NewAnomaly]: ...


class AnomalyReader(Protocol):
    """Reads anomalies back for the exception queue and the digest.
    Read-only; dispositions go through Risk's own endpoint, not this context."""

    async def get_anomalies(
        self, *, engagement_id: str, anomaly_ids: list[str]
    ) -> list[NewAnomaly]: ...


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail`` — its own minimal
    protocol, same reasoning as every other context's."""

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
    ) -> None: ...
