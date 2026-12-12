"""Application service for the Accounting Sync context (QuickBooks + MYOB).

Orchestrates the OAuth2 connect flow, incremental read-only syncs with a
reconciliation proof, continuous monitoring on newly synced data, the weekly
digest, and the scheduled-job queue — for both providers, through the same
service. The service never touches HTTP or SQL directly — it talks to the
ports in ``domain/ports.py``.

Read-first, write-never: the only provider calls this service makes are GETs
and the token endpoint. Journals are never read (QuickBooks ``JournalEntry``
query and MYOB ``GeneralLedger/JournalTransaction`` are on the clients'
never-called lists — the trial-balance proof is the balance check).
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from auditmind_api.accounting_sync.application.exceptions import (
    AccountingApiError,
    AccountingBridgeNotWiredError,
    AccountingNeedsReconnectError,
    AccountingNotConfiguredError,
    AccountingNotConnectedError,
    AccountingTokenCipherMissingError,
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
    ResourceResult,
    SyncedRecord,
    SyncJob,
    SyncResource,
    SyncRun,
    SyncRunStatus,
    SyncTrigger,
)
from auditmind_api.accounting_sync.domain.monitoring import (
    DIGEST_MAX_ITEMS,
    cost_of_waiting_for_transaction,
    digest_overflow,
    rank_queue,
)
from auditmind_api.accounting_sync.domain.ports import (
    AccountingApiClient,
    AccountingSyncRepository,
    AnomalyReader,
    AuditTrailRecorder,
    RuleScanPort,
    TokenCipher,
    TransactionSink,
)
from auditmind_api.accounting_sync.domain.rate_limits import (
    MAX_JOB_RETRIES,
    MYOB_CALLS_PER_DAY_PER_KEY,
    QB_REFRESH_TOKEN_TTL_DAYS_FALLBACK,
    REFRESH_EARLY_SECONDS,
    RateLimitTracker,
    job_backoff_delay_minutes,
    utcnow,
)
from auditmind_api.accounting_sync.domain.sync import (
    MYOB_SCOPES,
    QB_SCOPES,
    SYNC_ORDER,
    TRANSACTION_RESOURCES,
    TrialBalanceTotals,
    build_reconciliation,
    extract_myob_trial_balance_totals,
    extract_quickbooks_trial_balance_totals,
    map_myob_bank_to_transaction,
    map_myob_invoice_to_transaction,
    map_quickbooks_bank_to_transaction,
    map_quickbooks_invoice_to_transaction,
    parse_provider_datetime,
    provider_id_key,
)
from auditmind_api.shared.errors import ValidationError

OAUTH_STATE_TTL_MINUTES = 10
SYNC_JOB_INTERVAL_HOURS = 24
DIGEST_JOB_INTERVAL_HOURS = 24 * 7


@dataclass(frozen=True)
class ProviderConfig:
    """Deployment configuration for one provider — OAuth2 client
    credentials. All three fields must be set for the provider to count as
    configured; the token-encryption key is separate (one per provider)."""

    client_id: str
    client_secret: str
    redirect_uri: str
    use_sandbox: bool = True  # QuickBooks only; MYOB has no sandbox flag here

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)


@dataclass(frozen=True)
class ConnectionStatusView:
    provider: Provider
    configured: bool
    token_cipher_configured: bool
    connection: AccountingConnection | None
    scopes: tuple[str, ...]
    calls_per_second: int
    calls_per_minute: int
    daily_limit: int | None
    daily_remaining: int | None


@dataclass(frozen=True)
class ConnectStarted:
    provider: Provider
    authorization_url: str
    state: str


@dataclass(frozen=True)
class JobOutcome:
    job_id: str
    engagement_id: str
    provider: Provider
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


def _record_provider_id(
    provider: Provider, resource: SyncResource, item: dict[str, Any]
) -> str | None:
    key = provider_id_key(provider, resource)
    if key is None:
        return None
    value = item.get(key)
    return str(value) if value else None


def _record_updated_at(provider: Provider, item: dict[str, Any]) -> datetime | None:
    if provider is Provider.QUICKBOOKS:
        meta = item.get("MetaData")
        raw = meta.get("LastUpdatedTime") if isinstance(meta, dict) else None
        return parse_provider_datetime(raw)
    return parse_provider_datetime(item.get("LastModified"))


def _scopes_for(provider: Provider) -> tuple[str, ...]:
    return QB_SCOPES if provider is Provider.QUICKBOOKS else MYOB_SCOPES


class AccountingSyncService:
    """The QuickBooks + MYOB sync + monitoring orchestrator."""

    def __init__(
        self,
        *,
        repository: AccountingSyncRepository,
        clients: dict[Provider, AccountingApiClient],
        token_ciphers: dict[Provider, TokenCipher | None],
        transaction_sink: TransactionSink | None,
        rule_scan: RuleScanPort | None,
        anomaly_reader: AnomalyReader | None,
        audit_recorder: AuditTrailRecorder,
        configs: dict[Provider, ProviderConfig],
    ) -> None:
        self._repository = repository
        self._clients = clients
        self._token_ciphers = token_ciphers
        self._transaction_sink = transaction_sink
        self._rule_scan = rule_scan
        self._anomaly_reader = anomaly_reader
        self._audit = audit_recorder
        self._configs = configs

    # --- connection ----------------------------------------------------------

    def _client(self, provider: Provider) -> AccountingApiClient:
        return self._clients[provider]

    def _config(self, provider: Provider) -> ProviderConfig:
        return self._configs[provider]

    async def connection_status(
        self, engagement_id: str, provider: Provider
    ) -> ConnectionStatusView:
        from auditmind_api.accounting_sync.domain.rate_limits import (
            MYOB_CALLS_PER_SECOND_PER_KEY,
            QB_CALLS_PER_MINUTE_PER_REALM,
            QB_CALLS_PER_SECOND_PER_REALM_APP,
        )

        connection = await self._repository.get_connection(engagement_id, provider)
        if provider is Provider.QUICKBOOKS:
            per_second = QB_CALLS_PER_SECOND_PER_REALM_APP
            per_minute = QB_CALLS_PER_MINUTE_PER_REALM
            daily_limit: int | None = None
        else:
            per_second = MYOB_CALLS_PER_SECOND_PER_KEY
            per_minute = MYOB_CALLS_PER_SECOND_PER_KEY * 60
            daily_limit = MYOB_CALLS_PER_DAY_PER_KEY
        remaining: int | None = None
        if connection is not None and daily_limit is not None:
            today = utcnow().date()
            if connection.calls_date == today:
                remaining = max(daily_limit - connection.calls_used, 0)
            else:
                remaining = daily_limit
        return ConnectionStatusView(
            provider=provider,
            configured=self._config(provider).is_configured,
            token_cipher_configured=self._token_ciphers.get(provider) is not None,
            connection=connection,
            scopes=_scopes_for(provider),
            calls_per_second=per_second,
            calls_per_minute=per_minute,
            daily_limit=daily_limit,
            daily_remaining=remaining,
        )

    async def start_connect(
        self, *, engagement_id: str, provider: Provider, actor_id: str
    ) -> ConnectStarted:
        self._require_configured(provider)
        self._require_cipher(provider)
        state = uuid.uuid4().hex
        verifier = generate_code_verifier()
        now = utcnow()
        await self._repository.create_oauth_state(
            OAuthState(
                state=state,
                engagement_id=engagement_id,
                provider=provider,
                actor_id=actor_id,
                code_verifier=verifier,
                expires_at=now + timedelta(minutes=OAUTH_STATE_TTL_MINUTES),
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action=f"{provider.value}.connect_started",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={"state": state, "provider": provider.value},
        )
        return ConnectStarted(
            provider=provider,
            authorization_url=self._client(provider).authorization_url(
                state=state, code_challenge=code_challenge(verifier)
            ),
            state=state,
        )

    async def complete_callback(
        self,
        *,
        engagement_id: str,
        provider: Provider,
        actor_id: str,
        state: str,
        code: str,
        tenant_id: str | None,
    ) -> AccountingConnection:
        """Completes the OAuth2 connect flow. ``tenant_id`` is the QuickBooks
        realm id (returned in the redirect as ``realmId``) or the MYOB
        company-file GUID (``businessId``) — both are required, because the
        provider never lists companies for this app (MYOB's old company-file
        list endpoint no longer returns files for new API keys)."""
        self._require_configured(provider)
        cipher = self._require_cipher(provider)
        stored = await self._repository.get_oauth_state(state)
        if (
            stored is None
            or stored.used
            or stored.engagement_id != engagement_id
            or stored.provider is not provider
        ):
            raise ValidationError(
                "The OAuth2 state is unknown, already used, or belongs to a "
                "different engagement or provider — restart the connect flow."
            )
        if stored.expires_at < utcnow():
            raise ValidationError(
                "The OAuth2 state expired (10 minutes) — restart the connect flow."
            )
        if not tenant_id:
            raise ValidationError(
                "The provider did not return a company id (QuickBooks realmId "
                "or MYOB businessId) — restart the connect flow."
            )
        await self._repository.mark_oauth_state_used(state)
        tokens = await self._client(provider).exchange_code(
            code=code, code_verifier=stored.code_verifier
        )
        now = utcnow()
        tracker = RateLimitTracker(provider=provider)
        existing = await self._repository.get_connection(engagement_id, provider)
        config = self._config(provider)
        refresh_expires_at: datetime | None = None
        if tokens.refresh_expires_in_seconds is not None:
            refresh_expires_at = now + timedelta(seconds=tokens.refresh_expires_in_seconds)
        elif provider is Provider.QUICKBOOKS:
            refresh_expires_at = now + timedelta(days=QB_REFRESH_TOKEN_TTL_DAYS_FALLBACK)
        connection_id = (
            existing.id
            if existing is not None and existing.tenant_id == tenant_id
            else str(uuid.uuid4())
        )
        connection = AccountingConnection(
            id=connection_id,
            engagement_id=engagement_id,
            provider=provider,
            tenant_id=tenant_id,
            tenant_name=tenant_id,
            scopes=tuple(tokens.scope.split()) if tokens.scope else _scopes_for(provider),
            status=ConnectionStatus.CONNECTED,
            is_demo_company=config.use_sandbox if provider is Provider.QUICKBOOKS else False,
            is_sandbox=config.use_sandbox if provider is Provider.QUICKBOOKS else False,
            access_token_expires_at=now + timedelta(seconds=tokens.expires_in_seconds),
            refresh_token_expires_at=refresh_expires_at,
            calls_used=tracker.calls_used,
            calls_date=tracker.calls_date,
            resource_watermarks=(existing.resource_watermarks if existing is not None else {}),
            last_synced_at=existing.last_synced_at if existing is not None else None,
        )
        connection = await self._repository.upsert_connection(connection)
        await self._repository.store_tokens(
            AccountingTokenSet(
                connection_id=connection.id,
                access_token_ciphertext=cipher.encrypt(tokens.access_token),
                refresh_token_ciphertext=cipher.encrypt(tokens.refresh_token),
                access_token_expires_at=connection.access_token_expires_at or now,
                refresh_token_expires_at=refresh_expires_at,
            )
        )
        await self._ensure_default_jobs(engagement_id, provider, connection.id, now)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action=f"{provider.value}.connected",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={
                "tenant_id": connection.tenant_id,
                "is_sandbox": connection.is_sandbox,
            },
        )
        return connection

    async def disconnect(
        self, *, engagement_id: str, provider: Provider, actor_id: str
    ) -> AccountingConnection:
        connection = await self._require_connection(engagement_id, provider)
        await self._repository.delete_tokens(connection.id)
        updated = AccountingConnection(
            **{
                **connection.__dict__,
                "status": ConnectionStatus.DISCONNECTED,
                "access_token_expires_at": None,
                "refresh_token_expires_at": None,
            }
        )
        updated = await self._repository.update_connection(updated)
        for job in await self._repository.list_jobs(engagement_id=engagement_id, provider=provider):
            if job.connection_id == connection.id and job.status is JobStatus.PENDING:
                await self._repository.update_job(
                    SyncJob(**{**job.__dict__, "status": JobStatus.DISABLED})
                )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action=f"{provider.value}.disconnected",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state={"tenant_id": connection.tenant_id},
            after_state={"status": ConnectionStatus.DISCONNECTED.value},
        )
        return updated

    # --- sync ------------------------------------------------------------------

    async def run_sync(
        self,
        *,
        engagement_id: str,
        provider: Provider,
        actor_id: str,
        trigger: SyncTrigger,
    ) -> SyncRun:
        connection = await self._require_connection(engagement_id, provider)
        if connection.status is not ConnectionStatus.CONNECTED:
            if connection.status is ConnectionStatus.NEEDS_RECONNECT:
                raise AccountingNeedsReconnectError(
                    f"{provider.value} needs reconnecting: the stored refresh "
                    "token is dead. Reconnect to continue syncing."
                )
            raise AccountingNotConnectedError(
                f"{provider.value} is not connected for this engagement — "
                "complete the connect flow first."
            )
        recent = await self._repository.list_sync_runs(
            engagement_id=engagement_id, provider=provider, limit=5
        )
        if any(r.status is SyncRunStatus.RUNNING for r in recent):
            raise ValidationError(f"A {provider.value} sync is already running.")
        self._require_sink()
        self._require_scan()
        self._require_reader()
        now = utcnow()
        run = await self._repository.create_sync_run(
            SyncRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                provider=provider,
                connection_id=connection.id,
                trigger=trigger,
                status=SyncRunStatus.RUNNING,
                triggered_by=actor_id,
                started_at=now,
            )
        )
        tracker = RateLimitTracker(
            provider=provider,
            calls_used=connection.calls_used,
            calls_date=connection.calls_date,
        )
        access_token, connection = await self._fresh_access_token(provider, connection)
        results: list[ResourceResult] = []
        trial_balance = TrialBalanceTotals(total_debit=None, total_credit=None)
        error: str | None = None
        watermarks = dict(connection.resource_watermarks)
        try:
            for resource in SYNC_ORDER:
                if resource is SyncResource.TRIAL_BALANCE:
                    result, trial_balance = await self._sync_trial_balance(
                        provider=provider,
                        connection=connection,
                        access_token=access_token,
                        tracker=tracker,
                        run_id=run.id,
                    )
                else:
                    result, new_watermark = await self._sync_resource(
                        provider=provider,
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
            AccountingConnection(
                **{
                    **connection.__dict__,
                    "calls_used": tracker.calls_used,
                    "calls_date": tracker.calls_date,
                    "resource_watermarks": watermarks,
                    "last_synced_at": finished,
                }
            )
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action=f"{provider.value}.sync_completed",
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
                provider=provider,
                actor_id=actor_id,
                sync_run_id=run.id,
            )
        except Exception as exc:  # noqa: BLE001 — monitoring is best-effort here
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=actor_id,
                action=f"{provider.value}.monitoring_failed",
                subject_type="sync_run",
                subject_id=run.id,
                before_state=None,
                after_state={"error": str(exc)},
            )
        return run

    async def _sync_resource(
        self,
        *,
        provider: Provider,
        connection: AccountingConnection,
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
                page_result = await self._client(provider).list_resource(
                    access_token=access_token,
                    tenant_id=connection.tenant_id,
                    resource=resource,
                    modified_since=watermark,
                    page=page,
                    tracker=tracker,
                )
                items.extend(page_result.items)
                if not page_result.has_more:
                    break
                page += 1
        except Exception as exc:  # noqa: BLE001 — per-resource failure is recorded
            return (
                ResourceResult(
                    resource=resource,
                    provider_count=len(items),
                    stored_count=0,
                    imported_transactions=0,
                    skipped_already_imported=0,
                    error=str(exc),
                ),
                None,
            )
        by_id: dict[str, dict[str, Any]] = {}
        newest: datetime | None = None
        for item in items:
            provider_id = _record_provider_id(provider, resource, item)
            if provider_id is None:
                continue
            by_id[provider_id] = item
            updated = _record_updated_at(provider, item)
            if updated is not None and (newest is None or updated > newest):
                newest = updated
        records = [
            SyncedRecord(
                id=str(uuid.uuid4()),
                engagement_id=connection.engagement_id,
                provider=provider,
                connection_id=connection.id,
                resource=resource,
                provider_id=provider_id,
                updated_at_provider=_record_updated_at(provider, item),
                payload=item,
                sync_run_id=run_id,
            )
            for provider_id, item in by_id.items()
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
                provider_ids: list[str] = []
                for provider_id, item in by_id.items():
                    record = self._map_transaction(provider, resource, item)
                    if record is None:
                        continue
                    mapped.append(record)
                    provider_ids.append(provider_id)
                already = await sink.existing_provider_ids(
                    engagement_id=connection.engagement_id,
                    provider=provider,
                    provider_ids=provider_ids,
                )
                fresh = [
                    record
                    for record, provider_id in zip(mapped, provider_ids, strict=True)
                    if provider_id not in already
                ]
                skipped = len(mapped) - len(fresh)
                if fresh:
                    await sink.import_transactions(
                        engagement_id=connection.engagement_id,
                        records=fresh,
                        created_by=actor_id,
                    )
                    imported = len(fresh)
            except Exception as exc:  # noqa: BLE001 — snapshots stored; import retries next run
                import_error = str(exc)
        new_watermark = (
            newest.isoformat().replace("+00:00", "Z") if newest is not None else watermark
        )
        return (
            ResourceResult(
                resource=resource,
                provider_count=len(by_id),
                stored_count=len(by_id),
                imported_transactions=imported,
                skipped_already_imported=skipped,
                error=import_error,
            ),
            new_watermark if import_error is None else watermark,
        )

    @staticmethod
    def _map_transaction(
        provider: Provider, resource: SyncResource, item: dict[str, Any]
    ) -> dict[str, Any] | None:
        if provider is Provider.QUICKBOOKS:
            if resource is SyncResource.BANK_TRANSACTIONS:
                return map_quickbooks_bank_to_transaction(item)
            kind = "bill" if resource is SyncResource.BILLS else "invoice"
            return map_quickbooks_invoice_to_transaction(item, kind=kind)
        if resource is SyncResource.BANK_TRANSACTIONS:
            return map_myob_bank_to_transaction(item)
        kind = "bill" if resource is SyncResource.BILLS else "invoice"
        return map_myob_invoice_to_transaction(item, kind=kind)

    async def _sync_trial_balance(
        self,
        *,
        provider: Provider,
        connection: AccountingConnection,
        access_token: str,
        tracker: RateLimitTracker,
        run_id: str,
    ) -> tuple[ResourceResult, TrialBalanceTotals]:
        try:
            report = await self._client(provider).get_trial_balance(
                access_token=access_token,
                tenant_id=connection.tenant_id,
                tracker=tracker,
            )
        except Exception as exc:  # noqa: BLE001 — per-resource failure is recorded
            return (
                ResourceResult(
                    resource=SyncResource.TRIAL_BALANCE,
                    provider_count=0,
                    stored_count=0,
                    imported_transactions=0,
                    skipped_already_imported=0,
                    error=str(exc),
                ),
                TrialBalanceTotals(total_debit=None, total_credit=None),
            )
        if provider is Provider.QUICKBOOKS:
            totals = extract_quickbooks_trial_balance_totals(
                report if isinstance(report, dict) else {}
            )
        else:
            totals = extract_myob_trial_balance_totals(report)
        await self._repository.upsert_synced_records(
            [
                SyncedRecord(
                    id=str(uuid.uuid4()),
                    engagement_id=connection.engagement_id,
                    provider=provider,
                    connection_id=connection.id,
                    resource=SyncResource.TRIAL_BALANCE,
                    provider_id="trial-balance",
                    updated_at_provider=None,
                    payload=report if isinstance(report, dict) else {"Items": report},
                    sync_run_id=run_id,
                )
            ]
        )
        return (
            ResourceResult(
                resource=SyncResource.TRIAL_BALANCE,
                provider_count=1,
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
        provider: Provider,
        actor_id: str,
        sync_run_id: str | None = None,
    ) -> MonitoringRun:
        connection = await self._require_connection(engagement_id, provider)
        now = utcnow()
        run = await self._repository.create_monitoring_run(
            MonitoringRun(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                provider=provider,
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
            action=f"{provider.value}.monitoring_completed",
            subject_type="monitoring_run",
            subject_id=finished.id,
            before_state=None,
            after_state={
                "new_anomalies": len(new_anomalies),
                "sync_run_id": sync_run_id,
            },
        )
        return finished

    async def exception_queue(self, engagement_id: str, provider: Provider) -> list[dict[str, Any]]:
        """The triage-first exception queue: open anomalies raised by
        monitoring runs, risk-ranked, each with its cost of waiting."""
        runs = await self._repository.list_monitoring_runs(
            engagement_id=engagement_id, provider=provider, limit=50
        )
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

    async def generate_digest(
        self, *, engagement_id: str, provider: Provider, actor_id: str
    ) -> MonitoringDigest:
        """The weekly digest: open provider-sourced exceptions detected since
        the last digest, risk-ranked and capped — the overflow is counted,
        not hidden."""
        latest = await self._repository.latest_digest(engagement_id, provider)
        since = latest.generated_at if latest is not None else None
        anomaly_ids = await self._repository.list_monitoring_anomaly_ids_since(
            engagement_id=engagement_id, provider=provider, since=since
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
                provider=provider,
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
            action=f"{provider.value}.digest_generated",
            subject_type="monitoring_digest",
            subject_id=digest.id,
            before_state=None,
            after_state={
                "total_open": digest.total_open,
                "overflow_count": digest.overflow_count,
            },
        )
        return digest

    def redirect_uri(self, provider: Provider) -> str:
        return self._config(provider).redirect_uri

    # --- read-only history -----------------------------------------------------

    async def list_sync_runs(
        self, engagement_id: str, provider: Provider, limit: int
    ) -> list[SyncRun]:
        return await self._repository.list_sync_runs(
            engagement_id=engagement_id, provider=provider, limit=limit
        )

    async def get_sync_run(self, run_id: str) -> SyncRun | None:
        return await self._repository.get_sync_run(run_id)

    async def list_monitoring_runs(
        self, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringRun]:
        return await self._repository.list_monitoring_runs(
            engagement_id=engagement_id, provider=provider, limit=limit
        )

    async def list_digests(
        self, engagement_id: str, provider: Provider, limit: int
    ) -> list[MonitoringDigest]:
        return await self._repository.list_digests(
            engagement_id=engagement_id, provider=provider, limit=limit
        )

    # --- jobs ------------------------------------------------------------------

    async def list_jobs(
        self, engagement_id: str, provider: Provider | None = None
    ) -> list[SyncJob]:
        return await self._repository.list_jobs(engagement_id=engagement_id, provider=provider)

    async def run_due_jobs(
        self, *, actor_id: str, now: datetime | None = None, engagement_id: str | None = None
    ) -> list[JobOutcome]:
        """Executes every due job in the queue. Each job is its own unit of
        work: a failure is retried with exponential backoff (2^retries
        minutes, capped at 60) and, after 5 failures, marked FAILED with an
        audit event."""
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
                        provider=job.provider,
                        actor_id=actor_id,
                        trigger=SyncTrigger.SCHEDULED,
                    )
                elif job.kind is JobKind.MONITORING:
                    await self.run_monitoring(
                        engagement_id=job.engagement_id,
                        provider=job.provider,
                        actor_id=actor_id,
                    )
                elif job.kind is JobKind.DIGEST:
                    await self.generate_digest(
                        engagement_id=job.engagement_id,
                        provider=job.provider,
                        actor_id=actor_id,
                    )
                detail = f"{job.provider.value} {job.kind.value} completed"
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
                        provider=job.provider,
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
                        action=f"{job.provider.value}.job_failed",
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
                            provider=job.provider,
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
                            provider=job.provider,
                            kind=job.kind,
                            status=JobStatus.PENDING,
                            detail=f"retry {retry_count}: {exc}",
                        )
                    )
        return outcomes

    # --- internals ---------------------------------------------------------------

    def _require_configured(self, provider: Provider) -> None:
        if not self._config(provider).is_configured:
            env_vars = {
                Provider.QUICKBOOKS: (
                    "AUDITMIND_QUICKBOOKS_CLIENT_ID, "
                    "AUDITMIND_QUICKBOOKS_CLIENT_SECRET and "
                    "AUDITMIND_QUICKBOOKS_REDIRECT_URI"
                ),
                Provider.MYOB: (
                    "AUDITMIND_MYOB_CLIENT_ID, AUDITMIND_MYOB_CLIENT_SECRET "
                    "and AUDITMIND_MYOB_REDIRECT_URI"
                ),
            }[provider]
            raise AccountingNotConfiguredError(
                f"{provider.value} is not configured: set {env_vars} "
                "(or the matching Key Vault secrets)."
            )

    def _require_sink(self) -> TransactionSink:
        if self._transaction_sink is None:
            raise AccountingBridgeNotWiredError(
                "The accounting transaction-import bridge is not wired — the "
                "application factory wires it through the composition root."
            )
        return self._transaction_sink

    def _require_scan(self) -> RuleScanPort:
        if self._rule_scan is None:
            raise AccountingBridgeNotWiredError(
                "The accounting rule-scan bridge is not wired — the "
                "application factory wires it through the composition root."
            )
        return self._rule_scan

    def _require_reader(self) -> AnomalyReader:
        if self._anomaly_reader is None:
            raise AccountingBridgeNotWiredError(
                "The accounting anomaly-read bridge is not wired — the "
                "application factory wires it through the composition root."
            )
        return self._anomaly_reader

    def _require_cipher(self, provider: Provider) -> TokenCipher:
        cipher = self._token_ciphers.get(provider)
        if cipher is None:
            env_var = (
                "AUDITMIND_QUICKBOOKS_TOKEN_ENCRYPTION_KEY"
                if provider is Provider.QUICKBOOKS
                else "AUDITMIND_MYOB_TOKEN_ENCRYPTION_KEY"
            )
            raise AccountingTokenCipherMissingError(
                f"{provider.value} token encryption is not configured: set "
                f"{env_var} (or the matching Key Vault secret) before "
                "connecting."
            )
        return cipher

    async def _require_connection(
        self, engagement_id: str, provider: Provider
    ) -> AccountingConnection:
        connection = await self._repository.get_connection(engagement_id, provider)
        if connection is None:
            raise AccountingNotConnectedError(
                f"No {provider.value} connection exists for engagement " f"{engagement_id}."
            )
        return connection

    async def _ensure_default_jobs(
        self, engagement_id: str, provider: Provider, connection_id: str, now: datetime
    ) -> None:
        existing = await self._repository.list_jobs(engagement_id=engagement_id, provider=provider)
        kinds = {job.kind for job in existing if job.status is JobStatus.PENDING}
        if JobKind.SYNC not in kinds:
            await self._repository.create_job(
                SyncJob(
                    id=str(uuid.uuid4()),
                    engagement_id=engagement_id,
                    provider=provider,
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
                    provider=provider,
                    connection_id=connection_id,
                    kind=JobKind.DIGEST,
                    interval_hours=DIGEST_JOB_INTERVAL_HOURS,
                    status=JobStatus.PENDING,
                    next_run_at=now + timedelta(hours=DIGEST_JOB_INTERVAL_HOURS),
                )
            )

    async def _fresh_access_token(
        self, provider: Provider, connection: AccountingConnection
    ) -> tuple[str, AccountingConnection]:
        """Returns a usable access token, rotating the refresh token when the
        access token is expired or expiring within 5 minutes. Rotation stores
        the new pair before returning — a failed refresh never leaves a
        half-rotated token behind."""
        tokens = await self._repository.get_tokens(connection.id)
        if tokens is None:
            raise AccountingNotConnectedError(
                f"No {provider.value} tokens are stored for this engagement — " "reconnect."
            )
        cipher = self._require_cipher(provider)
        now = utcnow()
        if tokens.refresh_token_expires_at is not None and (
            tokens.refresh_token_expires_at <= now
            or (
                connection.refresh_token_expires_at is not None
                and connection.refresh_token_expires_at <= now
            )
        ):
            raise AccountingNeedsReconnectError(
                f"The {provider.value} refresh token has expired — reconnect "
                "to continue syncing."
            )
        access_expires = connection.access_token_expires_at or tokens.access_token_expires_at
        if access_expires - now > timedelta(seconds=REFRESH_EARLY_SECONDS):
            return cipher.decrypt(tokens.access_token_ciphertext), connection
        try:
            refreshed = await self._client(provider).refresh_access_token(
                refresh_token=cipher.decrypt(tokens.refresh_token_ciphertext)
            )
        except AccountingApiError as exc:
            if "invalid_grant" in str(exc):
                await self._repository.delete_tokens(connection.id)
                await self._repository.update_connection(
                    AccountingConnection(
                        **{
                            **connection.__dict__,
                            "status": ConnectionStatus.NEEDS_RECONNECT,
                            "access_token_expires_at": None,
                            "refresh_token_expires_at": None,
                        }
                    )
                )
                raise AccountingNeedsReconnectError(
                    f"{provider.value} rejected the refresh token "
                    "(invalid_grant) — the stored tokens have been discarded; "
                    "reconnect to continue."
                ) from exc
            raise
        access_expires_at = now + timedelta(seconds=refreshed.expires_in_seconds)
        refresh_expires_at: datetime | None = None
        if refreshed.refresh_expires_in_seconds is not None:
            refresh_expires_at = now + timedelta(seconds=refreshed.refresh_expires_in_seconds)
        elif provider is Provider.QUICKBOOKS:
            refresh_expires_at = now + timedelta(days=QB_REFRESH_TOKEN_TTL_DAYS_FALLBACK)
        await self._repository.store_tokens(
            AccountingTokenSet(
                connection_id=connection.id,
                access_token_ciphertext=cipher.encrypt(refreshed.access_token),
                refresh_token_ciphertext=cipher.encrypt(refreshed.refresh_token),
                access_token_expires_at=access_expires_at,
                refresh_token_expires_at=refresh_expires_at,
            )
        )
        updated = await self._repository.update_connection(
            AccountingConnection(
                **{
                    **connection.__dict__,
                    "access_token_expires_at": access_expires_at,
                    "refresh_token_expires_at": refresh_expires_at,
                }
            )
        )
        return refreshed.access_token, updated
