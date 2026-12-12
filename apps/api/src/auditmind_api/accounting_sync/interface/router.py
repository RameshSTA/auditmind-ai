"""HTTP routes for the Accounting Sync context (QuickBooks + MYOB).

Read-first, write-never: every sync endpoint only ever reads from the
provider. Each route re-checks engagement membership (and role, where the
action writes) against the database, never from the JWT — the same gate
every other context uses. Every mutating route writes an audit event
through the service.

The provider is a path segment (``quickbooks`` or ``myob``) — one router
serves both, because the sync shape is identical and only the provider's
endpoints, pagination and limits differ (see ``domain/sync.py``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from auditmind_api.accounting_sync.application.services import (
    AccountingSyncService,
    ConnectionStatusView,
)
from auditmind_api.accounting_sync.domain.entities import (
    MonitoringDigest,
    MonitoringRun,
    Provider,
    SyncJob,
    SyncRun,
    SyncTrigger,
)
from auditmind_api.accounting_sync.domain.monitoring import COST_OF_WAITING_LABEL
from auditmind_api.accounting_sync.domain.sync import MYOB_SCOPES, QB_SCOPES, SYNC_ORDER
from auditmind_api.accounting_sync.interface.dependencies import (
    get_accounting_sync_service,
)
from auditmind_api.accounting_sync.interface.schemas import CallbackRequest
from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.errors import ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["accounting-sync"])


def _provider_or_400(raw: str) -> Provider:
    try:
        return Provider(raw.strip().lower())
    except ValueError as exc:
        raise ValidationError(
            f"Unknown accounting provider {raw!r} — expected one of: "
            + ", ".join(p.value for p in Provider)
            + "."
        ) from exc


def _scopes_for(provider: Provider) -> tuple[str, ...]:
    return QB_SCOPES if provider is Provider.QUICKBOOKS else MYOB_SCOPES


def _connection_response(view: ConnectionStatusView, provider: Provider) -> dict[str, object]:
    connection = view.connection
    if connection is None:
        return {
            "provider": provider.value,
            "configured": view.configured,
            "token_cipher_configured": view.token_cipher_configured,
            "connected": False,
            "connection": None,
            "scopes": list(view.scopes),
            "calls_per_second": view.calls_per_second,
            "calls_per_minute": view.calls_per_minute,
            "daily_limit": view.daily_limit,
            "daily_remaining": view.daily_remaining,
            "live_sync": "not_wired",
            "detail": (
                f"No {provider.value} organisation is connected for this "
                "engagement yet. Complete the connect flow to run the first sync."
            ),
        }
    return {
        "provider": provider.value,
        "configured": view.configured,
        "token_cipher_configured": view.token_cipher_configured,
        "connected": connection.status.value == "connected",
        "connection": {
            "id": connection.id,
            "tenant_id": connection.tenant_id,
            "tenant_name": connection.tenant_name,
            "status": connection.status.value,
            "token_health": connection.token_health,
            "is_sandbox": connection.is_sandbox,
            "is_demo_company": connection.is_demo_company,
            "access_token_expires_at": (
                connection.access_token_expires_at.isoformat()
                if connection.access_token_expires_at
                else None
            ),
            "refresh_token_expires_at": (
                connection.refresh_token_expires_at.isoformat()
                if connection.refresh_token_expires_at
                else None
            ),
            "calls_used": connection.calls_used,
            "calls_date": (connection.calls_date.isoformat() if connection.calls_date else None),
            "last_synced_at": (
                connection.last_synced_at.isoformat() if connection.last_synced_at else None
            ),
        },
        "scopes": list(connection.scopes),
        "calls_per_second": view.calls_per_second,
        "calls_per_minute": view.calls_per_minute,
        "daily_limit": view.daily_limit,
        "daily_remaining": view.daily_remaining,
        "live_sync": "not_run" if connection.last_synced_at is None else "synced",
        "journals": (
            "not_called — journals are the raw ledger and are never read by "
            "this sync (QuickBooks JournalEntry / MYOB JournalTransaction); "
            "the trial-balance proof is the balance check"
        ),
    }


def _proof_response(proof: Any) -> dict[str, object] | None:
    if proof is None:
        return None
    return {
        "per_resource": proof.per_resource,
        "trial_balance_total_debit": (
            str(proof.trial_balance_total_debit)
            if proof.trial_balance_total_debit is not None
            else None
        ),
        "trial_balance_total_credit": (
            str(proof.trial_balance_total_credit)
            if proof.trial_balance_total_credit is not None
            else None
        ),
        "trial_balance_balanced": proof.trial_balance_balanced,
        "is_demo_company": proof.is_demo_company,
        "balanced": proof.balanced,
    }


def _sync_run_response(run: SyncRun) -> dict[str, object]:
    return {
        "id": run.id,
        "engagement_id": run.engagement_id,
        "provider": run.provider.value,
        "connection_id": run.connection_id,
        "trigger": run.trigger.value,
        "status": run.status.value,
        "resource_results": [
            {
                "resource": r.resource.value,
                "provider_count": r.provider_count,
                "stored_count": r.stored_count,
                "imported_transactions": r.imported_transactions,
                "skipped_already_imported": r.skipped_already_imported,
                "error": r.error,
            }
            for r in run.resource_results
        ],
        "reconciliation": _proof_response(run.reconciliation),
        "error": run.error,
        "duration_ms": run.duration_ms,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _monitoring_run_response(run: MonitoringRun) -> dict[str, object]:
    return {
        "id": run.id,
        "engagement_id": run.engagement_id,
        "provider": run.provider.value,
        "connection_id": run.connection_id,
        "sync_run_id": run.sync_run_id,
        "status": run.status.value,
        "new_anomaly_ids": run.new_anomaly_ids,
        "new_anomaly_count": len(run.new_anomaly_ids),
        "cost_of_waiting": run.cost_of_waiting,
        "cost_of_waiting_basis": COST_OF_WAITING_LABEL,
        "error": run.error,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _digest_response(digest: MonitoringDigest) -> dict[str, object]:
    return {
        "id": digest.id,
        "engagement_id": digest.engagement_id,
        "provider": digest.provider.value,
        "week_start": digest.week_start.isoformat(),
        "generated_at": digest.generated_at.isoformat() if digest.generated_at else None,
        "generated_by": digest.generated_by,
        "items": digest.items,
        "total_open": digest.total_open,
        "shown": len(digest.items),
        "overflow_count": digest.overflow_count,
        "cost_of_waiting_basis": COST_OF_WAITING_LABEL,
    }


def _job_response(job: SyncJob) -> dict[str, object]:
    return {
        "id": job.id,
        "engagement_id": job.engagement_id,
        "provider": job.provider.value,
        "connection_id": job.connection_id,
        "kind": job.kind.value,
        "interval_hours": job.interval_hours,
        "status": job.status.value,
        "next_run_at": job.next_run_at.isoformat() if job.next_run_at else None,
        "retry_count": job.retry_count,
        "next_attempt_at": (job.next_attempt_at.isoformat() if job.next_attempt_at else None),
        "last_error": job.last_error,
        "last_run_at": job.last_run_at.isoformat() if job.last_run_at else None,
    }


# --- connection ---------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/accounting/{provider}/connection")
async def get_accounting_connection(
    engagement_id: str,
    provider: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """The provider connection state for an engagement: configured /
    connected / tenant / scopes / token health / rate limits. The honest
    state until a real sync runs is ``live_sync: "not_run"``."""
    resolved = _provider_or_400(provider)
    view = await service.connection_status(membership.engagement_id, resolved)
    return _connection_response(view, resolved)


@router.post("/v1/engagements/{engagement_id}/accounting/{provider}/connect")
async def connect_accounting(
    engagement_id: str,
    provider: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Starts the OAuth2 connect flow (PKCE S256, state stored server-side):
    returns the real authorisation URL the user must be redirected to.
    Refuses with 503 when the provider is not configured or no
    token-encryption key is set — a token must never be stored unencrypted."""
    resolved = _provider_or_400(provider)
    started = await service.start_connect(
        engagement_id=membership.engagement_id,
        provider=resolved,
        actor_id=str(user.id),
    )
    return {
        "provider": resolved.value,
        "authorization_url": started.authorization_url,
        "state": started.state,
        "scopes": list(_scopes_for(resolved)),
        "sync_resources": [r.value for r in SYNC_ORDER],
    }


@router.post("/v1/engagements/{engagement_id}/accounting/{provider}/callback")
async def accounting_callback(
    engagement_id: str,
    provider: str,
    body: CallbackRequest,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Completes the OAuth2 connect flow: verifies the stored state,
    exchanges the code (PKCE verifier), stores the encrypted tokens, and
    creates the default scheduled jobs (sync every 24h, digest every 168h).
    Returns the connection summary — never any token."""
    resolved = _provider_or_400(provider)
    await service.complete_callback(
        engagement_id=membership.engagement_id,
        provider=resolved,
        actor_id=str(user.id),
        state=body.state,
        code=body.code.strip(),
        tenant_id=body.tenant_id.strip() or None,
    )
    view = await service.connection_status(membership.engagement_id, resolved)
    return _connection_response(view, resolved)


@router.post("/v1/engagements/{engagement_id}/accounting/{provider}/disconnect")
async def disconnect_accounting(
    engagement_id: str,
    provider: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Disconnects the provider: the stored tokens are deleted and the
    scheduled jobs are disabled. Synced snapshots and run history are kept
    — they are audit evidence, not credentials."""
    resolved = _provider_or_400(provider)
    await service.disconnect(
        engagement_id=membership.engagement_id,
        provider=resolved,
        actor_id=str(user.id),
    )
    view = await service.connection_status(membership.engagement_id, resolved)
    return _connection_response(view, resolved)


# --- setup checklist ---------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/accounting/{provider}/setup")
async def get_accounting_setup(
    engagement_id: str,
    provider: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """The setup checklist: what is configured here vs what the operator must
    still create in the provider's developer portal. The full steps (app,
    redirect URI, scopes, sandbox) are in
    docs/scheduled-jobs-quickbooks-myob-wave-c.md; this endpoint returns the
    deployment-specific values (redirect URI, scopes, limits) so the UI can
    show them next to the checklist instead of a stale copy."""
    resolved = _provider_or_400(provider)
    view = await service.connection_status(membership.engagement_id, resolved)
    if resolved is Provider.QUICKBOOKS:
        limits: dict[str, object] = {
            "per_minute_per_realm": 500,
            "per_second_per_realm_app": 10,
            "batch_per_minute_per_realm": 40,
            "batch_max_payloads": 30,
            "report_per_minute_unverified": 200,
            "query_max_results": 1000,
        }
        steps = [
            "Create an Intuit developer account and app at developer.intuit.com.",
            "Add the redirect URI above to the app (exact match).",
            "Request the scope above (com.intuit.quickbooks.accounting).",
            "Copy the client id + secret into AUDITMIND_QUICKBOOKS_CLIENT_ID and "
            "AUDITMIND_QUICKBOOKS_CLIENT_SECRET.",
            "Set AUDITMIND_QUICKBOOKS_TOKEN_ENCRYPTION_KEY (Fernet key).",
            "Use the sandbox company first (AUDITMIND_QUICKBOOKS_USE_SANDBOX=true); "
            "switch to production only after the app is approved.",
        ]
        notes = [
            "No live sync has run until the first sync completes — the "
            "connection reports live_sync not_run until then.",
            "QuickBooks offers no read-only accounting scope: the sync "
            "requests the accounting scope and never writes — the read-first "
            "guarantee is the client's allowlist, not the scope.",
            "JournalEntry is never queried and the batch endpoint is never used.",
            "The 200/min report limit is UNVERIFIED — reported by secondary "
            "guides only, not Intuit's limits article — re-verify before "
            "relying on it.",
        ]
    else:
        limits = {
            "per_second_per_api_key": 8,
            "per_day_per_api_key": 1_000_000,
            "page_size_max": 400,
        }
        steps = [
            "Register a developer app in the MYOB developer portal "
            "(my.myob.com.au developer apps) and note the API key (= client id).",
            "Add the redirect URI above to the app (exact match).",
            "Request the granular scopes above (sme-company-file, "
            "sme-general-ledger, sme-sale, sme-purchase, sme-contact).",
            "Copy the API key + secret into AUDITMIND_MYOB_CLIENT_ID and "
            "AUDITMIND_MYOB_CLIENT_SECRET.",
            "Set AUDITMIND_MYOB_TOKEN_ENCRYPTION_KEY (Fernet key).",
            "Authorise with a company-file administrator account — only "
            "administrators can approve MYOB OAuth requests.",
        ]
        notes = [
            "No live sync has run until the first sync completes — the "
            "connection reports live_sync not_run until then.",
            "MYOB signals rate limiting with HTTP 403 + RateLimitError, not 429.",
            "JournalTransaction is never called; the trial-balance proof is " "the balance check.",
            "If a company file answers 404 on the trial balance, the proof "
            "reports balanced unknown, never balanced.",
        ]
    return {
        "provider": resolved.value,
        "configured": view.configured,
        "token_cipher_configured": view.token_cipher_configured,
        "redirect_uri": service.redirect_uri(resolved) or None,
        "scopes": list(_scopes_for(resolved)),
        "sync_resources": [resource.value for resource in SYNC_ORDER],
        "limits": limits,
        "developer_portal_steps": steps,
        "notes": notes,
    }


# --- sync ----------------------------------------------------------------------


@router.post("/v1/engagements/{engagement_id}/accounting/{provider}/sync")
async def sync_accounting(
    engagement_id: str,
    provider: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Runs an incremental sync (deltas via stored watermarks, never a full
    re-pull) and the monitoring pass on the newly synced data. Returns the
    run with its reconciliation proof — counts and balances tied back to the
    provider. An unbalanced trial balance fails the proof (``balanced:
    false``), it does not get hidden."""
    resolved = _provider_or_400(provider)
    run = await service.run_sync(
        engagement_id=membership.engagement_id,
        provider=resolved,
        actor_id=str(user.id),
        trigger=SyncTrigger.MANUAL,
    )
    return _sync_run_response(run)


@router.get("/v1/engagements/{engagement_id}/accounting/{provider}/sync-runs")
async def list_accounting_sync_runs(
    engagement_id: str,
    provider: str,
    limit: int = Query(default=20, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    resolved = _provider_or_400(provider)
    runs = await service.list_sync_runs(membership.engagement_id, resolved, limit)
    return {"runs": [_sync_run_response(r) for r in runs]}


# --- monitoring ------------------------------------------------------------------


@router.post("/v1/engagements/{engagement_id}/accounting/{provider}/monitoring/run")
async def run_accounting_monitoring(
    engagement_id: str,
    provider: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Re-runs the rule engine over the engagement's current transactions
    and records the newly raised anomalies with their cost of waiting."""
    resolved = _provider_or_400(provider)
    run = await service.run_monitoring(
        engagement_id=membership.engagement_id,
        provider=resolved,
        actor_id=str(user.id),
    )
    return _monitoring_run_response(run)


@router.get("/v1/engagements/{engagement_id}/accounting/{provider}/monitoring/queue")
async def accounting_exception_queue(
    engagement_id: str,
    provider: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """The triage-first exception queue: open anomalies raised by monitoring
    runs, risk-ranked, each with its cost of waiting."""
    resolved = _provider_or_400(provider)
    queue = await service.exception_queue(membership.engagement_id, resolved)
    return {
        "provider": resolved.value,
        "items": queue,
        "total_open": len(queue),
        "cost_of_waiting_basis": COST_OF_WAITING_LABEL,
    }


@router.get("/v1/engagements/{engagement_id}/accounting/{provider}/monitoring/digests")
async def list_accounting_digests(
    engagement_id: str,
    provider: str,
    limit: int = Query(default=20, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    resolved = _provider_or_400(provider)
    digests = await service.list_digests(membership.engagement_id, resolved, limit)
    return {"digests": [_digest_response(d) for d in digests]}


@router.post("/v1/engagements/{engagement_id}/accounting/{provider}/monitoring/digests")
async def generate_accounting_digest(
    engagement_id: str,
    provider: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Generates the weekly digest: open exceptions since the last digest,
    risk-ranked and capped — the overflow is counted, not hidden."""
    resolved = _provider_or_400(provider)
    digest = await service.generate_digest(
        engagement_id=membership.engagement_id,
        provider=resolved,
        actor_id=str(user.id),
    )
    return _digest_response(digest)


# --- jobs ------------------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/accounting/jobs")
async def list_accounting_jobs(
    engagement_id: str,
    provider: str | None = Query(default=None),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    resolved = _provider_or_400(provider) if provider is not None else None
    jobs = await service.list_jobs(membership.engagement_id, resolved)
    return {"jobs": [_job_response(job) for job in jobs]}


@router.post("/v1/engagements/{engagement_id}/accounting/jobs/run-due")
async def run_due_accounting_jobs(
    engagement_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: AccountingSyncService = Depends(get_accounting_sync_service),
) -> dict[str, object]:
    """Executes the due scheduled jobs for this engagement (sync every 24h,
    digest every 168h). The scheduler entry point calls this — the job
    table is the queue, and a failure is retried with exponential backoff
    (2^retries minutes, capped at 60); after 5 failures the job is FAILED
    with an audit event."""
    outcomes = await service.run_due_jobs(
        actor_id=str(user.id), engagement_id=membership.engagement_id
    )
    return {
        "outcomes": [
            {
                "job_id": o.job_id,
                "engagement_id": o.engagement_id,
                "provider": o.provider.value,
                "kind": o.kind.value,
                "status": o.status.value,
                "detail": o.detail,
            }
            for o in outcomes
        ]
    }
