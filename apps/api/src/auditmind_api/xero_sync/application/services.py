"""Application service for the Xero Sync & Continuous Monitoring context.

Orchestrates the OAuth2 connect flow, incremental read-only syncs with a
reconciliation proof, continuous monitoring on newly synced data, the weekly
digest, and the scheduled-job queue. The service never touches HTTP or SQL
directly — it talks to the ports in ``domain/ports.py``.

Read-first, write-never: the only Xero calls this service makes are GETs and
the token endpoint. Lock dates are read from the Organisation endpoint and
stored; there is no write path for them to guard, and the Journals endpoint
is never called (it is premium-tier only).
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.xero_sync.application.benchmarking import (
    benchmark_for_engagement,
)
from auditmind_api.xero_sync.application.exceptions import (
    XeroApiError,
    XeroBridgeNotWiredError,
    XeroNeedsReconnectError,
    XeroNotConfiguredError,
    XeroNotConnectedError,
    XeroTokenCipherMissingError,
    XeroWebhookError,
)
from auditmind_api.xero_sync.domain.entities import (
    ConnectionStatus,
    JobKind,
    JobStatus,
    MonitoringDigest,
    MonitoringRun,
    OAuthState,
    ResourceResult,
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
from auditmind_api.xero_sync.domain.monitoring import (
    DIGEST_MAX_ITEMS,
    cost_of_waiting_for_transaction,
    digest_overflow,
    rank_queue,
)
from auditmind_api.xero_sync.domain.ports import (
    AnomalyReader,
    AuditTrailRecorder,
    RuleScanPort,
    TokenCipher,
    TransactionSink,
    XeroApiClient,
    XeroSyncRepository,
)
from auditmind_api.xero_sync.domain.rate_limits import (
    MAX_JOB_RETRIES,
    REFRESH_EARLY_SECONDS,
    REFRESH_TOKEN_TTL_DAYS,
    RateLimitTracker,
    job_backoff_delay_minutes,
    utcnow,
)
from auditmind_api.xero_sync.domain.sync import (
    SCOPES,
    SYNC_ORDER,
    TRANSACTION_RESOURCES,
    TrialBalanceTotals,
    build_reconciliation,
    extract_trial_balance_totals,
    map_bank_transaction_to_transaction,
    map_invoice_to_transaction,
    parse_xero_datetime,
)
from auditmind_api.xero_sync.domain.webhook import verify_webhook_signature

OAUTH_STATE_TTL_MINUTES = 10
SYNC_JOB_INTERVAL_HOURS = 24
DIGEST_JOB_INTERVAL_HOURS = 24 * 7


@dataclass(frozen=True)
class XeroSyncConfig:
    """Deployment configuration for this context — OAuth2 client credentials
    plus the webhook key. All four come from ``Settings`` (env / Key Vault)."""

    client_id: str
    client_secret: str
    redirect_uri: str
    webhook_key: str = ""

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)


@dataclass(frozen=True)
class ConnectionStatusView:
    configured: bool
    token_cipher_configured: bool
    webhook_configured: bool
    connection: XeroConnection | None
    scopes: tuple[str, ...]
    daily_limit: int
    daily_remaining: int | None


@dataclass(frozen=True)
class ConnectStarted:
    authorization_url: str
    state: str


@dataclass(frozen=True)
class JobOutcome:
    job_id: str
    engagement_id: str
    kind: JobKind
    status: JobStatus
    detail: str | None


def generate_code_verifier() -> str:
    """PKCE code verifier: 43–128 URL-safe characters (RFC 7636)."""
    return secrets.token_urlsafe(32)


def code_challenge(verifier: str) -> str:
    """PKCE S256 challenge for a verifier."""
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("utf-8").rstrip("=")


def _record_xero_id(resource: SyncResource, item: dict[str, Any]) -> str | None:
    keys = {
        SyncResource.CONTACTS: "ContactID",
        SyncResource.INVOICES: "InvoiceID",
        SyncResource.BILLS: "InvoiceID",
        SyncResource.ACCOUNTS: "AccountID",
        SyncResource.BANK_TRANSACTIONS: "BankTransactionID",
        SyncResource.TRIAL_BALANCE: None,
    }
    key = keys[resource]
    if key is None:
        return None
    value = item.get(key)
    return str(value) if value else None


class XeroSyncService:
    """The Xero sync + monitoring orchestrator."""

    def __init__(
        self,
        *,
        repository: XeroSyncRepository,
        client: XeroApiClient,
        token_cipher: TokenCipher | None,
        transaction_sink: TransactionSink | None,
        rule_scan: RuleScanPort | None,
        anomaly_reader: AnomalyReader | None,
        audit_recorder: AuditTrailRecorder,
        config: XeroSyncConfig,
    ) -> None:
        self._repository = repository
        self._client = client
        self._token_cipher = token_cipher
        self._transaction_sink = transaction_sink
        self._rule_scan = rule_scan
        self._anomaly_reader = anomaly_reader
        self._audit = audit_recorder
        self._config = config

    # --- connection ----------------------------------------------------------

    async def connection_status(self, engagement_id: str) -> ConnectionStatusView:
        from auditmind_api.xero_sync.domain.rate_limits import daily_limit_for_tier

        connection = await self._repository.get_connection(engagement_id)
        tier = connection.tier if connection is not None else XeroTier.UNKNOWN
        daily_limit = daily_limit_for_tier(tier)
        remaining: int | None = None
        if connection is not None:
            today = utcnow().date()
            if connection.daily_calls_date == today:
                remaining = max(daily_limit - connection.daily_calls_used, 0)
            else:
                remaining = daily_limit
        return ConnectionStatusView(
            configured=self._config.is_configured,
            token_cipher_configured=self._token_cipher is not None,
            webhook_configured=bool(self._config.webhook_key),
            connection=connection,
            scopes=SCOPES,
            daily_limit=daily_limit,
            daily_remaining=remaining,
        )

    async def start_connect(self, *, engagement_id: str, actor_id: str) -> ConnectStarted:
        self._require_configured()
        self._require_cipher()
        state = uuid.uuid4().hex
        verifier = generate_code_verifier()
        now = utcnow()
        await self._repository.create_oauth_state(
            OAuthState(
                state=state,
                engagement_id=engagement_id,
                actor_id=actor_id,
                code_verifier=verifier,
                expires_at=now + timedelta(minutes=OAUTH_STATE_TTL_MINUTES),
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.connect_started",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={"state": state},
        )
        return ConnectStarted(
            authorization_url=self._client.authorization_url(
                state=state, code_challenge=code_challenge(verifier)
            ),
            state=state,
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
        self._require_configured()
        cipher = self._require_cipher()
        stored = await self._repository.get_oauth_state(state)
        if stored is None or stored.used or stored.engagement_id != engagement_id:
            raise ValidationError(
                "The OAuth2 state is unknown, already used, or belongs to a "
                "different engagement — restart the connect flow."
            )
        if stored.expires_at < utcnow():
            raise ValidationError(
                "The OAuth2 state expired (10 minutes) — restart the connect flow."
            )
        await self._repository.mark_oauth_state_used(state)
        tokens = await self._client.exchange_code(code=code, code_verifier=stored.code_verifier)
        connections = await self._client.list_connections(access_token=tokens.access_token)
        chosen = self._pick_tenant(connections, tenant_id)
        now = utcnow()
        tracker = RateLimitTracker()
        org = await self._client.get_organisation(
            access_token=tokens.access_token,
            tenant_id=chosen["tenant_id"],
            tracker=tracker,
            tier=XeroTier.UNKNOWN,
        )
        existing = await self._repository.get_connection(engagement_id)
        connection_id = (
            existing.id
            if existing is not None and existing.tenant_id == chosen["tenant_id"]
            else str(uuid.uuid4())
        )
        connection = XeroConnection(
            id=connection_id,
            engagement_id=engagement_id,
            tenant_id=chosen["tenant_id"],
            tenant_name=chosen.get("tenant_name") or org.tenant_name,
            tenant_type=chosen.get("tenant_type"),
            scopes=tuple(tokens.scope.split()) if tokens.scope else SCOPES,
            tier=existing.tier if existing is not None else XeroTier.UNKNOWN,
            status=ConnectionStatus.CONNECTED,
            period_lock_date=org.period_lock_date,
            end_of_year_lock_date=org.end_of_year_lock_date,
            is_demo_company=org.is_demo_company,
            access_token_expires_at=now + timedelta(seconds=tokens.expires_in_seconds),
            refresh_token_expires_at=now + timedelta(days=REFRESH_TOKEN_TTL_DAYS),
            daily_calls_used=tracker.daily_calls_used,
            daily_calls_date=tracker.daily_calls_date,
            resource_watermarks=(existing.resource_watermarks if existing is not None else {}),
            last_synced_at=existing.last_synced_at if existing is not None else None,
        )
        connection = await self._repository.upsert_connection(connection)
        await self._repository.store_tokens(
            XeroTokenSet(
                connection_id=connection.id,
                access_token_ciphertext=cipher.encrypt(tokens.access_token),
                refresh_token_ciphertext=cipher.encrypt(tokens.refresh_token),
                access_token_expires_at=connection.access_token_expires_at or now,
                refresh_token_expires_at=connection.refresh_token_expires_at or now,
            )
        )
        await self._ensure_default_jobs(engagement_id, connection.id, now)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.connected",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={
                "tenant_id": connection.tenant_id,
                "tenant_name": connection.tenant_name,
                "is_demo_company": connection.is_demo_company,
            },
        )
        return connection

    async def disconnect(self, *, engagement_id: str, actor_id: str) -> XeroConnection:
        connection = await self._require_connection(engagement_id)
        await self._repository.delete_tokens(connection.id)
        updated = XeroConnection(
            **{
                **connection.__dict__,
                "status": ConnectionStatus.DISCONNECTED,
                "access_token_expires_at": None,
                "refresh_token_expires_at": None,
            }
        )
        updated = await self._repository.update_connection(updated)
        for job in await self._repository.list_jobs(engagement_id=engagement_id):
            if job.connection_id == connection.id and job.status is JobStatus.PENDING:
                await self._repository.update_job(
                    SyncJob(
                        **{
                            **job.__dict__,
                            "status": JobStatus.DISABLED,
                        }
                    )
                )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.disconnected",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state={"tenant_id": connection.tenant_id},
            after_state={"status": ConnectionStatus.DISCONNECTED.value},
        )
        return updated

    async def set_tier(
        self, *, engagement_id: str, actor_id: str, tier: XeroTier
    ) -> XeroConnection:
        """Sets the operator-declared tier. Xero exposes no tier on its API,
        so this is a human declaration from the organisation's actual Xero
        subscription — it only ever *raises* the daily budget above the
        conservative 1,000/day default, and it never enables the Journals
        endpoint (premium-tier only, not called in any tier)."""
        connection = await self._require_connection(engagement_id)
        updated = await self._repository.update_connection(
            XeroConnection(**{**connection.__dict__, "tier": tier})
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.tier_set",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state={"tier": connection.tier.value},
            after_state={"tier": tier.value},
        )
        return updated

    # --- sync ------------------------------------------------------------------

    async def run_sync(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        trigger: SyncTrigger,
    ) -> SyncRun:
        connection = await self._require_connection(engagement_id)
        if connection.status is not ConnectionStatus.CONNECTED:
            if connection.status is ConnectionStatus.NEEDS_RECONNECT:
                raise XeroNeedsReconnectError(
                    "Xero needs reconnecting: the stored refresh token is dead "
                    "(60-day refresh tokens lapse). Reconnect to continue syncing."
                )
            raise XeroNotConnectedError(
                "Xero is not connected for this engagement — complete the " "connect flow first."
            )
        recent = await self._repository.list_sync_runs(engagement_id=engagement_id, limit=5)
        if any(r.status is SyncRunStatus.RUNNING for r in recent):
            raise ValidationError("A sync is already running for this engagement.")
        # Fail closed before any Xero call when a bridge is missing: a
        # partial run would hide a deployment misconfiguration as a Xero
        # hiccup, and a sync without its monitoring step is not a sync.
        self._require_sink()
        self._require_scan()
        self._require_reader()
        now = utcnow()
        run = await self._repository.create_sync_run(
            SyncRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                connection_id=connection.id,
                trigger=trigger,
                status=SyncRunStatus.RUNNING,
                triggered_by=actor_id,
                started_at=now,
            )
        )
        tracker = RateLimitTracker(
            daily_calls_used=connection.daily_calls_used,
            daily_calls_date=connection.daily_calls_date,
        )
        access_token, connection = await self._fresh_access_token(connection)
        results: list[ResourceResult] = []
        trial_balance = TrialBalanceTotals(total_debit=None, total_credit=None)
        error: str | None = None
        watermarks = dict(connection.resource_watermarks)
        try:
            org = await self._client.get_organisation(
                access_token=access_token,
                tenant_id=connection.tenant_id,
                tracker=tracker,
                tier=connection.tier,
            )
            connection = XeroConnection(
                **{
                    **connection.__dict__,
                    "period_lock_date": org.period_lock_date,
                    "end_of_year_lock_date": org.end_of_year_lock_date,
                    "is_demo_company": org.is_demo_company,
                }
            )
            for resource in SYNC_ORDER:
                if resource is SyncResource.TRIAL_BALANCE:
                    result, trial_balance = await self._sync_trial_balance(
                        connection=connection,
                        access_token=access_token,
                        tracker=tracker,
                        run_id=run.id,
                    )
                else:
                    result, new_watermark = await self._sync_resource(
                        connection=connection,
                        access_token=access_token,
                        tracker=tracker,
                        run_id=run.id,
                        resource=resource,
                        actor_id=actor_id,
                    )
                    if new_watermark is not None:
                        watermarks[resource.value] = new_watermark
                results.append(result)
        except Exception as exc:  # a failed run is recorded, not swallowed
            error = str(exc)
        status = self._run_status(results, error)
        reconciliation = build_reconciliation(
            results=results,
            trial_balance=trial_balance,
            is_demo_company=connection.is_demo_company,
        )
        finished = utcnow()
        run = await self._repository.update_sync_run(
            SyncRun(
                **{
                    **run.__dict__,
                    "status": status,
                    "resource_results": results,
                    "reconciliation": reconciliation,
                    "error": error,
                    "finished_at": finished,
                }
            )
        )
        connection = await self._repository.update_connection(
            XeroConnection(
                **{
                    **connection.__dict__,
                    "daily_calls_used": tracker.daily_calls_used,
                    "daily_calls_date": tracker.daily_calls_date,
                    "resource_watermarks": watermarks,
                    "last_synced_at": finished,
                }
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.sync_completed",
            subject_type="sync_run",
            subject_id=run.id,
            before_state=None,
            after_state={
                "status": status.value,
                "trigger": trigger.value,
                "balanced": reconciliation.balanced,
                "error": error,
            },
        )
        # Continuous monitoring: newly synced data re-runs the rule engine.
        # A monitoring failure never fails the sync that already proved itself.
        try:
            await self.run_monitoring(
                engagement_id=engagement_id,
                actor_id=actor_id,
                sync_run_id=run.id,
            )
        except Exception as exc:  # noqa: BLE001 — monitoring is best-effort here
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=actor_id,
                action="xero.monitoring_failed",
                subject_type="sync_run",
                subject_id=run.id,
                before_state=None,
                after_state={"error": str(exc)},
            )
        return run

    async def _sync_resource(
        self,
        *,
        connection: XeroConnection,
        access_token: str,
        tracker: RateLimitTracker,
        run_id: str,
        resource: SyncResource,
        actor_id: str,
    ) -> tuple[ResourceResult, str | None]:
        watermark = connection.resource_watermarks.get(resource.value)
        items: list[dict[str, Any]] = []
        page = 1
        try:
            while True:
                page_result = await self._client.list_resource(
                    access_token=access_token,
                    tenant_id=connection.tenant_id,
                    resource=resource,
                    modified_since=watermark,
                    page=page,
                    tracker=tracker,
                    tier=connection.tier,
                )
                items.extend(page_result.items)
                if not page_result.has_more:
                    break
                page += 1
        except Exception as exc:  # noqa: BLE001 — per-resource failure is recorded
            return (
                ResourceResult(
                    resource=resource,
                    xero_count=len(items),
                    stored_count=0,
                    imported_transactions=0,
                    skipped_already_imported=0,
                    error=str(exc),
                ),
                None,
            )
        # Dedupe within the run, then upsert snapshots in Xero's recommended
        # batch size (~50 nodes/request).
        by_id: dict[str, dict[str, Any]] = {}
        newest: datetime | None = None
        for item in items:
            xero_id = _record_xero_id(resource, item)
            if xero_id is None:
                continue
            by_id[xero_id] = item
            updated = parse_xero_datetime(item.get("UpdatedDateUTC"))
            if updated is not None and (newest is None or updated > newest):
                newest = updated
        records = [
            SyncedRecord(
                id=str(uuid.uuid4()),
                engagement_id=connection.engagement_id,
                connection_id=connection.id,
                resource=resource,
                xero_id=xero_id,
                updated_date_utc=parse_xero_datetime(item.get("UpdatedDateUTC")),
                payload=item,
                sync_run_id=run_id,
            )
            for xero_id, item in by_id.items()
        ]
        for start in range(0, len(records), 50):
            await self._repository.upsert_synced_records(records[start : start + 50])
        imported = 0
        skipped = 0
        import_error: str | None = None
        if resource in TRANSACTION_RESOURCES:
            sink = self._require_sink()
            try:
                mapped: list[dict[str, Any]] = []
                xero_ids: list[str] = []
                for _xero_id, item in by_id.items():
                    if resource is SyncResource.BANK_TRANSACTIONS:
                        record = map_bank_transaction_to_transaction(item)
                    else:
                        record = map_invoice_to_transaction(item)
                    if record is None:
                        continue
                    mapped.append(record)
                    raw = record["raw_payload"]
                    xero_ids.append(
                        str(raw.get("xero_invoice_id") or raw.get("xero_bank_transaction_id") or "")
                    )
                already = await sink.existing_xero_ids(
                    engagement_id=connection.engagement_id, xero_ids=xero_ids
                )
                fresh = [
                    record
                    for record, xero_id in zip(mapped, xero_ids, strict=True)
                    if xero_id not in already
                ]
                skipped = len(mapped) - len(fresh)
                if fresh:
                    await sink.import_transactions(
                        engagement_id=connection.engagement_id,
                        records=fresh,
                        created_by=actor_id,
                    )
                    imported = len(fresh)
            except Exception as exc:  # noqa: BLE001 — snapshots are stored; import retries next run
                import_error = str(exc)
        new_watermark = (
            newest.isoformat().replace("+00:00", "Z") if newest is not None else watermark
        )
        return (
            ResourceResult(
                resource=resource,
                xero_count=len(by_id),
                stored_count=len(by_id),
                imported_transactions=imported,
                skipped_already_imported=skipped,
                error=import_error,
            ),
            # A failed import must not advance the watermark past the
            # unimported rows: the next sync re-reads them (deltas are
            # by UpdatedDateUTC, and the snapshots already hold them).
            new_watermark if import_error is None else watermark,
        )

    async def _sync_trial_balance(
        self,
        *,
        connection: XeroConnection,
        access_token: str,
        tracker: RateLimitTracker,
        run_id: str,
    ) -> tuple[ResourceResult, TrialBalanceTotals]:
        try:
            report = await self._client.get_trial_balance(
                access_token=access_token,
                tenant_id=connection.tenant_id,
                tracker=tracker,
                tier=connection.tier,
            )
        except Exception as exc:  # noqa: BLE001 — per-resource failure is recorded
            return (
                ResourceResult(
                    resource=SyncResource.TRIAL_BALANCE,
                    xero_count=0,
                    stored_count=0,
                    imported_transactions=0,
                    skipped_already_imported=0,
                    error=str(exc),
                ),
                TrialBalanceTotals(total_debit=None, total_credit=None),
            )
        totals = extract_trial_balance_totals(report)
        await self._repository.upsert_synced_records(
            [
                SyncedRecord(
                    id=str(uuid.uuid4()),
                    engagement_id=connection.engagement_id,
                    connection_id=connection.id,
                    resource=SyncResource.TRIAL_BALANCE,
                    xero_id="trial-balance",
                    updated_date_utc=None,
                    payload=report,
                    sync_run_id=run_id,
                )
            ]
        )
        return (
            ResourceResult(
                resource=SyncResource.TRIAL_BALANCE,
                xero_count=1,
                stored_count=1,
                imported_transactions=0,
                skipped_already_imported=0,
            ),
            totals,
        )

    @staticmethod
    def _run_status(results: list[ResourceResult], error: str | None) -> SyncRunStatus:
        if error is not None and not results:
            return SyncRunStatus.FAILED
        if error is not None or any(r.error is not None for r in results):
            return SyncRunStatus.PARTIAL
        return SyncRunStatus.SUCCEEDED

    # --- monitoring ------------------------------------------------------------

    async def run_monitoring(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        sync_run_id: str | None = None,
    ) -> MonitoringRun:
        connection = await self._require_connection(engagement_id)
        now = utcnow()
        run = await self._repository.create_monitoring_run(
            MonitoringRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                connection_id=connection.id,
                sync_run_id=sync_run_id,
                status=SyncRunStatus.RUNNING,
                started_at=now,
            )
        )
        try:
            new_anomalies = await self._require_scan().scan(engagement_id=engagement_id)
        except Exception as exc:  # noqa: BLE001 — a failed scan is recorded
            return await self._repository.update_monitoring_run(
                MonitoringRun(
                    **{
                        **run.__dict__,
                        "status": SyncRunStatus.FAILED,
                        "error": str(exc),
                        "finished_at": utcnow(),
                    }
                )
            )
        costs: dict[str, dict[str, object]] = {}
        for anomaly in new_anomalies:
            txn_date = anomaly.transaction_date or now.date()
            costs[anomaly.id] = cost_of_waiting_for_transaction(
                transaction_date=txn_date, detected_at=anomaly.detected_at
            )
        finished = await self._repository.update_monitoring_run(
            MonitoringRun(
                **{
                    **run.__dict__,
                    "status": SyncRunStatus.SUCCEEDED,
                    "new_anomaly_ids": [a.id for a in new_anomalies],
                    "cost_of_waiting": costs,
                    "finished_at": utcnow(),
                }
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.monitoring_completed",
            subject_type="monitoring_run",
            subject_id=finished.id,
            before_state=None,
            after_state={
                "new_anomalies": len(new_anomalies),
                "sync_run_id": sync_run_id,
            },
        )
        return finished

    async def exception_queue(self, engagement_id: str) -> list[dict[str, Any]]:
        """The triage-first exception queue: open anomalies raised by
        monitoring runs, risk-ranked, each with its cost of waiting. Dedupe
        is by anomaly id — an exception already triaged (no longer open)
        drops out of the queue, and a re-scan never re-queues it."""
        runs = await self._repository.list_monitoring_runs(engagement_id=engagement_id, limit=50)
        anomaly_ids: list[str] = []
        costs: dict[str, dict[str, object]] = {}
        run_by_anomaly: dict[str, str | None] = {}
        for run in runs:
            costs.update(run.cost_of_waiting)
            for anomaly_id in run.new_anomaly_ids:
                if anomaly_id not in anomaly_ids:
                    anomaly_ids.append(anomaly_id)
                run_by_anomaly[anomaly_id] = run.sync_run_id
        if not anomaly_ids:
            return []
        anomalies = await self._require_reader().get_anomalies(
            engagement_id=engagement_id, anomaly_ids=anomaly_ids
        )
        items: list[dict[str, Any]] = []
        for anomaly in anomalies:
            if anomaly.status != "open":
                continue
            items.append(
                {
                    "anomaly_id": anomaly.id,
                    "anomaly_type": anomaly.anomaly_type,
                    "severity": anomaly.severity,
                    "transaction_id": anomaly.transaction_id,
                    "detected_at": anomaly.detected_at.isoformat(),
                    "details": anomaly.details,
                    "sync_run_id": run_by_anomaly.get(anomaly.id),
                    "cost_of_waiting": costs.get(anomaly.id),
                }
            )
        return rank_queue(items)

    async def benchmark(
        self,
        *,
        engagement_id: str,
        industry: str | None = None,
        size_band: str = "unknown",
        annual_revenue_usd: Decimal | None = None,
        employee_count: int | None = None,
    ) -> dict[str, Any]:
        """The ACFE benchmarking view (Wave 8): the engagement's open
        monitoring alerts measured against the ACFE 2024 benchmark. A read
        only — it reuses the exception queue and needs no Xero connection.
        Every derived number carries the ACFE caveat (benchmark, never a
        prediction); see ``benchmarking.py`` for the limits built in."""
        alerts = await self.exception_queue(engagement_id)
        return benchmark_for_engagement(
            alerts=alerts,
            industry=industry,
            size_band=size_band,
            annual_revenue_usd=annual_revenue_usd,
            employee_count=employee_count,
        )

    async def generate_digest(self, *, engagement_id: str, actor_id: str) -> MonitoringDigest:
        """The weekly digest (not a live firehose): open Xero-sourced
        exceptions detected since the last digest, risk-ranked and capped —
        the overflow is counted, not hidden. Capacity-aware by construction:
        a team that cannot work 25 exceptions this week sees the count, not
        25 separate alerts."""
        latest = await self._repository.latest_digest(engagement_id)
        since = latest.generated_at if latest is not None else None
        anomaly_ids = await self._repository.list_monitoring_anomaly_ids_since(
            engagement_id=engagement_id, since=since
        )
        anomalies = await self._require_reader().get_anomalies(
            engagement_id=engagement_id, anomaly_ids=anomaly_ids
        )
        open_anomalies = [a for a in anomalies if a.status == "open"]
        now = utcnow()
        items = rank_queue(
            [
                {
                    "anomaly_id": a.id,
                    "anomaly_type": a.anomaly_type,
                    "severity": a.severity,
                    "transaction_id": a.transaction_id,
                    "detected_at": a.detected_at.isoformat(),
                    "cost_of_waiting": cost_of_waiting_for_transaction(
                        transaction_date=a.transaction_date or now.date(),
                        detected_at=a.detected_at,
                    ),
                }
                for a in open_anomalies
            ]
        )
        shown = items[:DIGEST_MAX_ITEMS]
        digest = await self._repository.create_digest(
            MonitoringDigest(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                week_start=(now.date() - timedelta(days=now.weekday())),
                generated_at=now,
                generated_by=actor_id,
                items=shown,
                total_open=len(items),
                overflow_count=digest_overflow(total_open=len(items), shown=len(shown)),
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="xero.digest_generated",
            subject_type="monitoring_digest",
            subject_id=digest.id,
            before_state=None,
            after_state={
                "total_open": digest.total_open,
                "overflow_count": digest.overflow_count,
            },
        )
        return digest

    # --- read-only history (used by the router's list/get endpoints) --------

    async def list_sync_runs(self, engagement_id: str, limit: int) -> list[SyncRun]:
        return await self._repository.list_sync_runs(engagement_id=engagement_id, limit=limit)

    async def get_sync_run(self, run_id: str) -> SyncRun | None:
        return await self._repository.get_sync_run(run_id)

    async def list_monitoring_runs(self, engagement_id: str, limit: int) -> list[MonitoringRun]:
        return await self._repository.list_monitoring_runs(engagement_id=engagement_id, limit=limit)

    async def list_digests(self, engagement_id: str, limit: int) -> list[MonitoringDigest]:
        return await self._repository.list_digests(engagement_id=engagement_id, limit=limit)

    @property
    def redirect_uri(self) -> str:
        return self._config.redirect_uri

    # --- jobs ------------------------------------------------------------------

    async def list_jobs(self, engagement_id: str) -> list[SyncJob]:
        return await self._repository.list_jobs(engagement_id=engagement_id)

    async def run_due_jobs(
        self, *, actor_id: str, now: datetime | None = None, engagement_id: str | None = None
    ) -> list[JobOutcome]:
        """Executes every due job in the queue. Each job is its own unit of
        work: a failure is retried with exponential backoff (2^retries
        minutes, capped at 60) and, after 5 failures, marked FAILED with an
        audit event — the alerting this deployment has until an external
        alerter is wired (see docs/xero-sync-wave2.md)."""
        current = now or utcnow()
        outcomes: list[JobOutcome] = []
        for job in await self._repository.list_due_jobs(now=current, engagement_id=engagement_id):
            running = await self._repository.update_job(
                SyncJob(**{**job.__dict__, "status": JobStatus.RUNNING})
            )
            try:
                if job.kind is JobKind.SYNC:
                    await self.run_sync(
                        engagement_id=job.engagement_id,
                        actor_id=actor_id,
                        trigger=SyncTrigger.SCHEDULED,
                    )
                elif job.kind is JobKind.MONITORING:
                    await self.run_monitoring(engagement_id=job.engagement_id, actor_id=actor_id)
                elif job.kind is JobKind.DIGEST:
                    await self.generate_digest(engagement_id=job.engagement_id, actor_id=actor_id)
                detail = f"{job.kind.value} completed"
                if job.interval_hours > 0:
                    next_run = current + timedelta(hours=job.interval_hours)
                    await self._repository.update_job(
                        SyncJob(
                            **{
                                **running.__dict__,
                                "status": JobStatus.PENDING,
                                "retry_count": 0,
                                "next_attempt_at": None,
                                "next_run_at": next_run,
                                "last_error": None,
                                "last_run_at": current,
                            }
                        )
                    )
                else:
                    await self._repository.update_job(
                        SyncJob(
                            **{
                                **running.__dict__,
                                "status": JobStatus.SUCCEEDED,
                                "retry_count": 0,
                                "next_attempt_at": None,
                                "last_error": None,
                                "last_run_at": current,
                            }
                        )
                    )
                outcomes.append(
                    JobOutcome(
                        job_id=job.id,
                        engagement_id=job.engagement_id,
                        kind=job.kind,
                        status=JobStatus.SUCCEEDED,
                        detail=detail,
                    )
                )
            except Exception as exc:  # noqa: BLE001 — one job must not kill the queue
                retry_count = job.retry_count + 1
                if retry_count >= MAX_JOB_RETRIES:
                    await self._repository.update_job(
                        SyncJob(
                            **{
                                **running.__dict__,
                                "status": JobStatus.FAILED,
                                "retry_count": retry_count,
                                "next_attempt_at": None,
                                "last_error": str(exc),
                                "last_run_at": current,
                            }
                        )
                    )
                    await self._audit.record(
                        engagement_id=job.engagement_id,
                        actor_id=actor_id,
                        action="xero.job_failed",
                        subject_type="sync_job",
                        subject_id=job.id,
                        before_state=None,
                        after_state={
                            "kind": job.kind.value,
                            "retries": retry_count,
                            "error": str(exc),
                        },
                    )
                    outcomes.append(
                        JobOutcome(
                            job_id=job.id,
                            engagement_id=job.engagement_id,
                            kind=job.kind,
                            status=JobStatus.FAILED,
                            detail=str(exc),
                        )
                    )
                else:
                    await self._repository.update_job(
                        SyncJob(
                            **{
                                **running.__dict__,
                                "status": JobStatus.PENDING,
                                "retry_count": retry_count,
                                "next_attempt_at": current
                                + timedelta(minutes=job_backoff_delay_minutes(retry_count)),
                                "last_error": str(exc),
                                "last_run_at": current,
                            }
                        )
                    )
                    outcomes.append(
                        JobOutcome(
                            job_id=job.id,
                            engagement_id=job.engagement_id,
                            kind=job.kind,
                            status=JobStatus.PENDING,
                            detail=f"retry {retry_count}: {exc}",
                        )
                    )
        return outcomes

    # --- webhooks ---------------------------------------------------------------

    def verify_webhook(self, *, payload: bytes, signature: str) -> bool:
        if not self._config.webhook_key:
            return False
        return verify_webhook_signature(
            secret=self._config.webhook_key, payload=payload, signature=signature
        )

    async def handle_webhook(self, *, tenant_id: str) -> SyncJob:
        """A verified webhook enqueues one incremental sync for the tenant —
        it never applies the event itself. Deltas come from the stored
        watermarks, so a burst of events collapses into one pending job, and
        the 5-second validation window is met because this returns before any
        Xero call is made."""
        connection = await self._repository.get_connection_by_tenant(tenant_id)
        if connection is None:
            raise XeroWebhookError(f"No connected engagement for Xero tenant {tenant_id}.")
        return await self._repository.get_or_create_pending_job(
            engagement_id=connection.engagement_id,
            connection_id=connection.id,
            kind=JobKind.SYNC,
            now=utcnow(),
        )

    # --- internals ---------------------------------------------------------------

    def _require_configured(self) -> None:
        if not self._config.is_configured:
            raise XeroNotConfiguredError(
                "Xero is not configured: set AUDITMIND_XERO_CLIENT_ID, "
                "AUDITMIND_XERO_CLIENT_SECRET and AUDITMIND_XERO_REDIRECT_URI "
                "(or the matching Key Vault secrets)."
            )

    def _require_sink(self) -> TransactionSink:
        if self._transaction_sink is None:
            raise XeroBridgeNotWiredError(
                "The Xero transaction-import bridge is not wired — the "
                "application factory wires it through the composition root."
            )
        return self._transaction_sink

    def _require_scan(self) -> RuleScanPort:
        if self._rule_scan is None:
            raise XeroBridgeNotWiredError(
                "The Xero rule-scan bridge is not wired — the application "
                "factory wires it through the composition root."
            )
        return self._rule_scan

    def _require_reader(self) -> AnomalyReader:
        if self._anomaly_reader is None:
            raise XeroBridgeNotWiredError(
                "The Xero anomaly-read bridge is not wired — the application "
                "factory wires it through the composition root."
            )
        return self._anomaly_reader

    def _require_cipher(self) -> TokenCipher:
        if self._token_cipher is None:
            raise XeroTokenCipherMissingError(
                "Xero token encryption is not configured: set "
                "AUDITMIND_XERO_TOKEN_ENCRYPTION_KEY (or the matching Key Vault "
                "secret) before connecting."
            )
        return self._token_cipher

    async def _require_connection(self, engagement_id: str) -> XeroConnection:
        connection = await self._repository.get_connection(engagement_id)
        if connection is None:
            raise NotFoundError(f"No Xero connection exists for engagement {engagement_id}.")
        return connection

    @staticmethod
    def _pick_tenant(connections: list[dict[str, Any]], tenant_id: str | None) -> dict[str, Any]:
        if tenant_id is not None:
            for connection in connections:
                if str(connection.get("tenantId")) == tenant_id:
                    return {
                        "tenant_id": str(connection["tenantId"]),
                        "tenant_name": str(connection.get("tenantName") or ""),
                        "tenant_type": str(connection.get("tenantType") or "") or None,
                    }
            raise ValidationError(
                f"Xero tenant {tenant_id} is not in the authorised connections "
                "for this token — pick one of the listed organisations."
            )
        if len(connections) == 1:
            connection = connections[0]
            return {
                "tenant_id": str(connection["tenantId"]),
                "tenant_name": str(connection.get("tenantName") or ""),
                "tenant_type": str(connection.get("tenantType") or "") or None,
            }
        raise ValidationError(
            "This Xero login authorises multiple organisations — pass "
            "tenant_id to choose which one to connect."
        )

    async def _ensure_default_jobs(
        self, engagement_id: str, connection_id: str, now: datetime
    ) -> None:
        existing = await self._repository.list_jobs(engagement_id=engagement_id)
        kinds = {job.kind for job in existing if job.status is JobStatus.PENDING}
        if JobKind.SYNC not in kinds:
            await self._repository.create_job(
                SyncJob(
                    id=str(uuid.uuid4()),
                    engagement_id=engagement_id,
                    connection_id=connection_id,
                    kind=JobKind.SYNC,
                    interval_hours=SYNC_JOB_INTERVAL_HOURS,
                    status=JobStatus.PENDING,
                    next_run_at=now + timedelta(hours=SYNC_JOB_INTERVAL_HOURS),
                )
            )
        if JobKind.DIGEST not in kinds:
            await self._repository.create_job(
                SyncJob(
                    id=str(uuid.uuid4()),
                    engagement_id=engagement_id,
                    connection_id=connection_id,
                    kind=JobKind.DIGEST,
                    interval_hours=DIGEST_JOB_INTERVAL_HOURS,
                    status=JobStatus.PENDING,
                    next_run_at=now + timedelta(hours=DIGEST_JOB_INTERVAL_HOURS),
                )
            )

    async def _fresh_access_token(self, connection: XeroConnection) -> tuple[str, XeroConnection]:
        """Returns a usable access token, rotating the refresh token when the
        access token is expired or expiring within 5 minutes. Rotation stores
        the new pair before returning — a failed refresh never leaves a
        half-rotated token behind."""
        tokens = await self._repository.get_tokens(connection.id)
        if tokens is None:
            raise XeroNotConnectedError(
                "No Xero tokens are stored for this engagement — reconnect."
            )
        cipher = self._require_cipher()
        now = utcnow()
        if tokens.refresh_token_expires_at <= now or (
            connection.refresh_token_expires_at is not None
            and connection.refresh_token_expires_at <= now
        ):
            raise XeroNeedsReconnectError(
                "The Xero refresh token has expired (60-day lifetime) — "
                "reconnect to continue syncing."
            )
        access_expires = connection.access_token_expires_at or tokens.access_token_expires_at
        if access_expires - now > timedelta(seconds=REFRESH_EARLY_SECONDS):
            return cipher.decrypt(tokens.access_token_ciphertext), connection
        try:
            refreshed = await self._client.refresh_access_token(
                refresh_token=cipher.decrypt(tokens.refresh_token_ciphertext)
            )
        except XeroApiError as exc:
            if "invalid_grant" in str(exc):
                await self._repository.delete_tokens(connection.id)
                await self._repository.update_connection(
                    XeroConnection(
                        **{
                            **connection.__dict__,
                            "status": ConnectionStatus.NEEDS_RECONNECT,
                            "access_token_expires_at": None,
                            "refresh_token_expires_at": None,
                        }
                    )
                )
                raise XeroNeedsReconnectError(
                    "Xero rejected the refresh token (invalid_grant) — the "
                    "stored tokens have been discarded; reconnect to continue."
                ) from exc
            raise
        access_expires_at = now + timedelta(seconds=refreshed.expires_in_seconds)
        refresh_expires_at = now + timedelta(days=REFRESH_TOKEN_TTL_DAYS)
        await self._repository.store_tokens(
            XeroTokenSet(
                connection_id=connection.id,
                access_token_ciphertext=cipher.encrypt(refreshed.access_token),
                refresh_token_ciphertext=cipher.encrypt(refreshed.refresh_token),
                access_token_expires_at=access_expires_at,
                refresh_token_expires_at=refresh_expires_at,
            )
        )
        updated = await self._repository.update_connection(
            XeroConnection(
                **{
                    **connection.__dict__,
                    "access_token_expires_at": access_expires_at,
                    "refresh_token_expires_at": refresh_expires_at,
                }
            )
        )
        return refreshed.access_token, updated
