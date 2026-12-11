"""Domain entities for the Xero Sync & Continuous Monitoring context.

Pure data — no SQL, no HTTP, no engine imports. This context owns the live
accounting-system sync (Wave 2 of the Power Plan): one Xero organisation
connected to one engagement, incremental read-only sync runs with a
reconciliation proof, and continuous monitoring (rule-engine re-runs on newly
synced data, a risk-ranked exception queue, and a weekly digest) on top.

Write-never: nothing in this context ever posts to Xero. There is no write
path to guard with lock dates — the lock dates are read from the Organisation
endpoint and stored so a future write path (not built here) can check them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


class XeroTier(str, Enum):
    """The Xero subscription tier, as declared by the operator.

    Xero exposes no tier field on its API, so this is never inferred from a
    response: ``UNKNOWN`` is the default and means "treat as the lowest tier"
    (1,000 calls/day, Journals never called). The operator sets it from the
    organisation's actual Xero subscription (see docs/xero-sync-wave2.md).
    """

    UNKNOWN = "unknown"
    STARTER = "starter"
    STANDARD = "standard"
    PREMIUM = "premium"  # Advanced tier and above


class ConnectionStatus(str, Enum):
    NOT_CONNECTED = "not_connected"
    CONNECTED = "connected"
    # Refresh failed with an unrecoverable error (e.g. invalid_grant after the
    # 60-day refresh token lapsed): the tokens are gone and a human must
    # reconnect. The connection row is kept so the history survives.
    NEEDS_RECONNECT = "needs_reconnect"
    DISCONNECTED = "disconnected"


class SyncResource(str, Enum):
    CONTACTS = "contacts"
    INVOICES = "invoices"
    BILLS = "bills"
    ACCOUNTS = "accounts"
    BANK_TRANSACTIONS = "bank_transactions"
    TRIAL_BALANCE = "trial_balance"


class SyncRunStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    # At least one resource synced and at least one failed — the per-resource
    # results on the run say which, so a partial run is resumable, not lost.
    PARTIAL = "partial"
    FAILED = "failed"


class SyncTrigger(str, Enum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    WEBHOOK = "webhook"


class JobKind(str, Enum):
    SYNC = "sync"
    MONITORING = "monitoring"
    DIGEST = "digest"


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DISABLED = "disabled"


@dataclass(frozen=True)
class XeroConnection:
    """One Xero organisation connected to one engagement.

    Tokens live in a separate table (``xero_sync.tokens``) as Fernet
    ciphertext — this entity carries only token *health* (expiry times), never
    token material. ``daily_calls_used`` / ``daily_calls_date`` are the
    persisted half of the rate-limit tracker (see domain/rate_limits.py).
    """

    id: str
    engagement_id: str
    tenant_id: str
    tenant_name: str
    tenant_type: str | None
    scopes: tuple[str, ...]
    tier: XeroTier
    status: ConnectionStatus
    # Read from GET /Organisation: PeriodLockDate / EndOfYearLockDate.
    period_lock_date: date | None
    end_of_year_lock_date: date | None
    is_demo_company: bool
    access_token_expires_at: datetime | None
    refresh_token_expires_at: datetime | None
    daily_calls_used: int
    daily_calls_date: date | None
    # Per-resource incremental-sync watermark: resource -> last
    # If-Modified-Since value (UTC ISO timestamp of the newest
    # UpdatedDateUTC seen). Empty means "never synced — full pull once".
    resource_watermarks: dict[str, str] = field(default_factory=dict)
    last_synced_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def token_health(self) -> str:
        """Plain-language token health for the UI: healthy / expiring soon /
        expired / no token. Computed from the stored expiry, never a live call."""
        if self.status is ConnectionStatus.NEEDS_RECONNECT:
            return "needs_reconnect"
        if self.access_token_expires_at is None:
            return "no_token"
        from datetime import UTC

        now = datetime.now(UTC)
        expires = self.access_token_expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        remaining = (expires - now).total_seconds()
        if remaining <= 0:
            return "expired"
        if remaining <= 300:
            return "expiring_soon"
        return "healthy"


@dataclass(frozen=True)
class XeroTokenSet:
    """One stored token pair, ciphertext only. The service encrypts before
    this is built and decrypts after it is read — plaintext tokens never
    enter a dataclass, a log line, or an API response."""

    connection_id: str
    access_token_ciphertext: str
    refresh_token_ciphertext: str
    access_token_expires_at: datetime
    refresh_token_expires_at: datetime


@dataclass(frozen=True)
class OAuthState:
    """One pending OAuth2 authorisation: the ``state`` the callback must echo
    and the PKCE ``code_verifier`` the token exchange must present. Short-lived
    (10 minutes) and single-use — the callback marks it used, so a replayed
    callback cannot exchange a second code."""

    state: str
    engagement_id: str
    actor_id: str
    code_verifier: str
    expires_at: datetime
    used: bool = False
    created_at: datetime | None = None


@dataclass(frozen=True)
class ResourceResult:
    """One resource's outcome inside a sync run — the raw material of the
    reconciliation proof."""

    resource: SyncResource
    xero_count: int
    stored_count: int
    imported_transactions: int
    skipped_already_imported: int
    error: str | None = None


@dataclass(frozen=True)
class ReconciliationProof:
    """The proof a sync run ties back to Xero: per-resource counts plus the
    trial-balance check. ``balanced`` is true only when every resource's
    stored count equals Xero's count *and* trial-balance debits equal
    credits — a run that cannot prove itself says so."""

    per_resource: dict[str, dict[str, object]]
    trial_balance_total_debit: Decimal | None
    trial_balance_total_credit: Decimal | None
    trial_balance_balanced: bool | None
    is_demo_company: bool
    balanced: bool


@dataclass(frozen=True)
class SyncRun:
    id: str
    engagement_id: str
    connection_id: str
    trigger: SyncTrigger
    status: SyncRunStatus
    resource_results: list[ResourceResult] = field(default_factory=list)
    reconciliation: ReconciliationProof | None = None
    error: str | None = None
    triggered_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def duration_ms(self) -> int | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return int((self.finished_at - self.started_at).total_seconds() * 1000)


@dataclass(frozen=True)
class SyncedRecord:
    """One Xero record's snapshot, stored verbatim (JSONB) so the sync is
    auditable without calling Xero again. Upserted by
    ``(connection_id, resource, xero_id)`` — an updated invoice refreshes its
    snapshot, it never creates a second row."""

    id: str
    engagement_id: str
    connection_id: str
    resource: SyncResource
    xero_id: str
    updated_date_utc: datetime | None
    payload: dict[str, object]
    sync_run_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class MonitoringRun:
    """One continuous-monitoring pass: the rule engine re-run over newly
    synced data, with the anomalies it newly raised and their cost of
    waiting. ``new_anomaly_ids`` is the dedupe anchor — an anomaly appears in
    exactly one monitoring run, and the digest reads from these runs."""

    id: str
    engagement_id: str
    connection_id: str
    sync_run_id: str | None
    status: SyncRunStatus
    new_anomaly_ids: list[str] = field(default_factory=list)
    # anomaly id -> {"months_undetected": int, "cost_of_waiting_usd": "9900.00"}
    cost_of_waiting: dict[str, dict[str, object]] = field(default_factory=dict)
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class MonitoringDigest:
    """One weekly digest — the anti-firehose: the week's open exceptions,
    risk-ranked, capped, with the overflow counted, not hidden."""

    id: str
    engagement_id: str
    week_start: date
    generated_at: datetime | None = None
    generated_by: str | None = None
    items: list[dict[str, object]] = field(default_factory=list)
    total_open: int = 0
    overflow_count: int = 0


@dataclass(frozen=True)
class SyncJob:
    """One scheduled job — the queue is the table, not a new scheduler
    service. Fixed-interval schedules (``interval_hours``) plus the same
    retry bookkeeping the embedding jobs established: ``retry_count`` /
    ``next_attempt_at`` with exponential backoff (2^retries minutes, capped
    at 60). A due job is executed by ``POST .../xero/jobs/run-due`` — the
    deployment wires its own cron (or a manual call) to that endpoint; the
    DB is the queue either way."""

    id: str
    engagement_id: str
    connection_id: str | None
    kind: JobKind
    interval_hours: int
    status: JobStatus
    next_run_at: datetime | None
    retry_count: int = 0
    next_attempt_at: datetime | None = None
    last_error: str | None = None
    last_run_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def is_due(self, now: datetime) -> bool:
        if self.status is not JobStatus.PENDING:
            return False
        due_at = self.next_attempt_at or self.next_run_at
        return due_at is not None and due_at <= now
