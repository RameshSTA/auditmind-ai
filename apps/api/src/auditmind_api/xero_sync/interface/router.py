"""HTTP routes for the Xero Sync & Continuous Monitoring context.

Read-first, write-never: every sync endpoint only ever reads from Xero.
Each route re-checks engagement membership (and role, where the action
writes) against the database, never from the JWT — the same gate every other
context uses. Every mutating route writes an audit event through the service.

The webhook route (``POST /v1/xero/webhooks``) is the one public route here:
Xero calls it, not a user, so it carries no engagement scope and no JWT —
it is authenticated by the HMAC-SHA256 ``x-xero-signature`` header instead,
and it only ever enqueues a sync job (never applies an event), so it answers
inside Xero's 5-second validation window.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS
from auditmind_api.xero_sync.application.exceptions import XeroWebhookError
from auditmind_api.xero_sync.application.services import (
    ConnectionStatusView,
    XeroSyncService,
)
from auditmind_api.xero_sync.domain.entities import (
    MonitoringDigest,
    MonitoringRun,
    SyncJob,
    SyncRun,
    SyncTrigger,
    XeroConnection,
    XeroTier,
)
from auditmind_api.xero_sync.domain.monitoring import COST_OF_WAITING_LABEL
from auditmind_api.xero_sync.domain.sync import SCOPES, SYNC_ORDER
from auditmind_api.xero_sync.interface.dependencies import get_xero_sync_service
from auditmind_api.xero_sync.interface.schemas import CallbackRequest, TierRequest

router = APIRouter(tags=["xero-sync"])


def _connection_response(
    view: ConnectionStatusView, connection: XeroConnection | None
) -> dict[str, object]:
    if connection is None:
        return {
            "configured": view.configured,
            "token_cipher_configured": view.token_cipher_configured,
            "webhook_configured": view.webhook_configured,
            "connected": False,
            "connection": None,
            "scopes": list(view.scopes),
            "daily_limit": view.daily_limit,
            "daily_remaining": view.daily_remaining,
            "live_sync": "not_wired",
            "detail": (
                "No Xero organisation is connected for this engagement yet. "
                "Complete the connect flow to run the first sync."
            ),
        }
    return {
        "configured": view.configured,
        "token_cipher_configured": view.token_cipher_configured,
        "webhook_configured": view.webhook_configured,
        "connected": connection.status.value == "connected",
        "connection": {
            "id": connection.id,
            "tenant_id": connection.tenant_id,
            "tenant_name": connection.tenant_name,
            "tenant_type": connection.tenant_type,
            "tier": connection.tier.value,
            "tier_source": (
                "operator-declared — Xero exposes no tier on its API; "
                "unknown means the 1,000/day Starter budget applies"
                if connection.tier is XeroTier.UNKNOWN
                else "operator-declared"
            ),
            "status": connection.status.value,
            "token_health": connection.token_health,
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
            "period_lock_date": (
                connection.period_lock_date.isoformat() if connection.period_lock_date else None
            ),
            "end_of_year_lock_date": (
                connection.end_of_year_lock_date.isoformat()
                if connection.end_of_year_lock_date
                else None
            ),
            "is_demo_company": connection.is_demo_company,
            "daily_calls_used": connection.daily_calls_used,
            "daily_calls_date": (
                connection.daily_calls_date.isoformat() if connection.daily_calls_date else None
            ),
            "last_synced_at": (
                connection.last_synced_at.isoformat() if connection.last_synced_at else None
            ),
        },
        "scopes": list(connection.scopes),
        "daily_limit": view.daily_limit,
        "daily_remaining": view.daily_remaining,
        "live_sync": ("not_run" if connection.last_synced_at is None else "synced"),
        "journals": (
            "not_called — the Journals endpoint is premium/Advanced-tier only "
            "and is never called by this sync"
        ),
        "bank_reconciliation": "stays inside Xero — this sync never claims it",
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
        "connection_id": run.connection_id,
        "trigger": run.trigger.value,
        "status": run.status.value,
        "resource_results": [
            {
                "resource": r.resource.value,
                "xero_count": r.xero_count,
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


@router.get("/v1/engagements/{engagement_id}/xero/connection")
async def get_xero_connection(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """The Xero connection state for an engagement: configured / connected /
    tenant / scopes / token health / tier / lock dates / daily budget. The
    honest state until a real sync runs is ``live_sync: "not_run"``."""
    view = await service.connection_status(membership.engagement_id)
    return _connection_response(view, view.connection)


@router.post("/v1/engagements/{engagement_id}/xero/connect")
async def connect_xero(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Starts the OAuth2 connect flow (PKCE S256, state stored server-side):
    returns the real authorisation URL the user must be redirected to.
    Refuses with 503 when Xero is not configured or no token-encryption key
    is set — a token must never be stored unencrypted."""
    started = await service.start_connect(
        engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return {
        "authorization_url": started.authorization_url,
        "state": started.state,
        "scopes": list(SCOPES),
    }


@router.post("/v1/engagements/{engagement_id}/xero/callback")
async def xero_callback(
    body: CallbackRequest,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Completes the OAuth2 connect flow: verifies the stored state, exchanges
    the code (PKCE verifier), lists the authorised organisations, stores the
    encrypted tokens, and records the tenant, lock dates, and demo flag.
    Returns the connection summary — never any token."""
    connection = await service.complete_callback(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        state=body.state,
        code=body.code.strip(),
        tenant_id=body.tenant_id,
    )
    view = await service.connection_status(membership.engagement_id)
    return _connection_response(view, connection)


@router.post("/v1/engagements/{engagement_id}/xero/disconnect")
async def disconnect_xero(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Disconnects Xero: the stored tokens are deleted and the scheduled jobs
    are disabled. Synced snapshots and run history are kept — they are audit
    evidence, not credentials."""
    connection = await service.disconnect(
        engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    view = await service.connection_status(membership.engagement_id)
    return _connection_response(view, connection)


@router.patch("/v1/engagements/{engagement_id}/xero/tier")
async def set_xero_tier(
    body: TierRequest,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Sets the operator-declared tier (see the TierRequest docs)."""
    try:
        tier = XeroTier(body.tier.strip().lower())
    except ValueError as exc:
        raise ValidationError(
            f"Unknown Xero tier {body.tier!r} — expected one of: "
            + ", ".join(t.value for t in XeroTier)
            + "."
        ) from exc
    connection = await service.set_tier(
        engagement_id=membership.engagement_id, actor_id=str(user.id), tier=tier
    )
    view = await service.connection_status(membership.engagement_id)
    return _connection_response(view, connection)


# --- sync ----------------------------------------------------------------------


@router.post("/v1/engagements/{engagement_id}/xero/sync")
async def sync_xero(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Runs an incremental sync (deltas via If-Modified-Since + stored
    watermarks, never a full re-pull) and the monitoring pass on the newly
    synced data. Returns the run with its reconciliation proof — counts and
    balances tied back to Xero."""
    run = await service.run_sync(
        engagement_id=membership.engagement_id,
        actor_id=str(user.id),
        trigger=SyncTrigger.MANUAL,
    )
    return _sync_run_response(run)


@router.get("/v1/engagements/{engagement_id}/xero/sync-runs")
async def list_xero_sync_runs(
    limit: int = 20,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    if limit < 1 or limit > 100:
        raise ValidationError("limit must be between 1 and 100.")
    runs = await service.list_sync_runs(membership.engagement_id, limit)
    return {"runs": [_sync_run_response(run) for run in runs]}


@router.get("/v1/engagements/{engagement_id}/xero/sync-runs/{run_id}")
async def get_xero_sync_run(
    run_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    run = await service.get_sync_run(run_id)
    if run is None or run.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Sync run {run_id} not found.")
    return _sync_run_response(run)


# --- monitoring ------------------------------------------------------------------


@router.post("/v1/engagements/{engagement_id}/xero/monitoring/run")
async def run_xero_monitoring(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Re-runs the rule engine over the engagement's current transactions
    and records the monitoring run (new anomalies + cost of waiting). The
    sync endpoint already runs this automatically after every sync; this
    endpoint is the standalone re-scan."""
    run = await service.run_monitoring(
        engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return _monitoring_run_response(run)


@router.get("/v1/engagements/{engagement_id}/xero/monitoring/runs")
async def list_xero_monitoring_runs(
    limit: int = 20,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    if limit < 1 or limit > 100:
        raise ValidationError("limit must be between 1 and 100.")
    runs = await service.list_monitoring_runs(membership.engagement_id, limit)
    return {"runs": [_monitoring_run_response(run) for run in runs]}


@router.get("/v1/engagements/{engagement_id}/xero/monitoring/queue")
async def get_xero_exception_queue(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """The triage-first exception queue: open anomalies raised by monitoring
    runs, risk-ranked, each with its ACFE-benchmark cost of waiting.
    Triage itself reuses Risk's disposition endpoint (``POST
    .../anomalies/{id}/disposition`` — dismissals need a reason, which feeds
    the judge); this queue never duplicates that action."""
    queue = await service.exception_queue(membership.engagement_id)
    return {
        "queue": queue,
        "count": len(queue),
        "cost_of_waiting_basis": COST_OF_WAITING_LABEL,
        "triage": (
            "Disposition lives on the Risk endpoint: POST "
            "/v1/engagements/{engagement_id}/anomalies/{anomaly_id}/disposition "
            "with status true_positive (confirm) or false_positive + reason "
            "(dismiss — the reason feeds the judge)."
        ),
    }


@router.get("/v1/engagements/{engagement_id}/xero/benchmarks")
async def get_xero_benchmarks(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
    industry: str | None = Query(None, max_length=80),
    size_band: str = Query("unknown", pattern="^(under_100|100_to_999|1000_plus|unknown)$"),
    annual_revenue_usd: Decimal | None = Query(None, ge=0),
    employees: int | None = Query(None, ge=0),
) -> dict[str, object]:
    """The ACFE benchmarking view (Wave 8): this engagement's open
    monitoring alerts measured against the ACFE 2024 benchmark — median
    loss for firms of this size, revenue at risk, the three most common
    schemes ranked by ACFE case frequency, and the benchmark cost of
    waiting on every open alert. Read-only; needs no Xero connection.

    Every derived number carries the ACFE caveat: ACFE is a survey of
    investigated cases, not a population sample, so every figure here is a
    benchmark for comparison, never a prediction for this client. The
    industry input is the client's context, echoed back — ACFE 2024 does
    not publish per-industry scheme rates, so the scheme ranking is the
    ACFE *overall* ranking and is labelled as such."""
    return await service.benchmark(
        engagement_id=membership.engagement_id,
        industry=industry,
        size_band=size_band,
        annual_revenue_usd=annual_revenue_usd,
        employee_count=employees,
    )


@router.get("/v1/engagements/{engagement_id}/xero/monitoring/digests")
async def list_xero_digests(
    limit: int = 10,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    if limit < 1 or limit > 50:
        raise ValidationError("limit must be between 1 and 50.")
    digests = await service.list_digests(membership.engagement_id, limit)
    return {"digests": [_digest_response(d) for d in digests]}


@router.post("/v1/engagements/{engagement_id}/xero/monitoring/digests")
async def generate_xero_digest(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Generates the weekly digest: open exceptions since the last digest,
    risk-ranked, capped at 25 with the overflow counted."""
    digest = await service.generate_digest(
        engagement_id=membership.engagement_id, actor_id=str(user.id)
    )
    return _digest_response(digest)


# --- jobs ------------------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/xero/jobs")
async def list_xero_jobs(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    jobs = await service.list_jobs(membership.engagement_id)
    return {"jobs": [_job_response(job) for job in jobs]}


@router.post("/v1/engagements/{engagement_id}/xero/jobs/run-due")
async def run_due_xero_jobs(
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Executes the due scheduled jobs for this engagement (sync, monitoring,
    digest). The deployment wires its own cron to this endpoint — the job
    table is the queue, not a new scheduler service. Retries use exponential
    backoff; a job that fails 5 times is marked FAILED with an audit event."""
    outcomes = await service.run_due_jobs(
        actor_id=str(user.id), engagement_id=membership.engagement_id
    )
    return {
        "outcomes": [
            {
                "job_id": outcome.job_id,
                "kind": outcome.kind.value,
                "status": outcome.status.value,
                "detail": outcome.detail,
            }
            for outcome in outcomes
        ],
        "run_at": datetime.now(UTC).isoformat(),
    }


# --- setup checklist ---------------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/xero/setup")
async def get_xero_setup(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """The setup checklist: what is configured here vs what the operator must
    still create in the Xero developer portal. The full steps (app type,
    redirect URI, scopes, tier) are in docs/xero-sync-wave2.md; this endpoint
    returns the deployment-specific values (redirect URI, scopes) so the UI
    can show them next to the checklist instead of a stale copy."""
    view = await service.connection_status(membership.engagement_id)
    return {
        "configured": view.configured,
        "token_cipher_configured": view.token_cipher_configured,
        "webhook_configured": view.webhook_configured,
        "redirect_uri": service.redirect_uri or None,
        "scopes": list(SCOPES),
        "sync_resources": [resource.value for resource in SYNC_ORDER],
        "limits": {
            "concurrent": 5,
            "per_minute_per_org": 60,
            "per_day_per_org_starter": 1000,
            "per_day_per_org_higher_plans": 5000,
            "per_minute_per_app": 10000,
            "page_size_max": 1000,
        },
        "developer_portal_steps": [
            "Create a Xero developer app (OAuth 2.0, web app) at developer.xero.com.",
            "Add the redirect URI above to the app (exact match).",
            "Request the scopes above (granular read-only scopes).",
            "Copy the client id + secret into AUDITMIND_XERO_CLIENT_ID and "
            "AUDITMIND_XERO_CLIENT_SECRET.",
            "Set AUDITMIND_XERO_TOKEN_ENCRYPTION_KEY (Fernet key) and AUDITMIND_XERO_WEBHOOK_KEY.",
            "Register the webhook URL https://<your-host>/v1/xero/webhooks in "
            "the developer portal.",
            "Check the organisation's Xero subscription tier and set it on "
            "the connection (unknown = 1,000/day).",
        ],
        "notes": [
            "No live sync has run until the first sync completes — the "
            "connection reports live_sync not_run until then.",
            "The Journals endpoint is premium/Advanced-tier only and is never called.",
            "Bank reconciliation stays inside Xero.",
            "A Xero developer app on the Core plan (A$35/month) covers the API "
            "access this sync needs; higher tiers raise the daily call budget.",
        ],
    }


# --- webhook ------------------------------------------------------------------------


@router.post("/v1/xero/webhooks")
async def xero_webhook(
    request: Request,
    service: XeroSyncService = Depends(get_xero_sync_service),
) -> dict[str, object]:
    """Xero webhook receiver. Verifies the HMAC-SHA256 signature, then
    enqueues one incremental sync for the tenant — it never applies the
    event itself, so it answers inside Xero's 5-second validation window.
    An unverifiable delivery is rejected (401) and Xero retries it."""
    payload = await request.body()
    signature = request.headers.get("x-xero-signature", "")
    if not service.verify_webhook(payload=payload, signature=signature):
        raise XeroWebhookError(
            "The webhook signature could not be verified (or no webhook key "
            "is configured) — delivery rejected."
        )
    try:
        body = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise XeroWebhookError("The webhook body is not valid JSON.") from exc
    tenant_id: str | None = None
    events = body.get("events") if isinstance(body, dict) else None
    if isinstance(events, list) and events:
        first = events[0]
        if isinstance(first, dict):
            tenant_id = str(first.get("tenantId") or "")
    if not tenant_id and isinstance(body, dict):
        tenant_id = str(body.get("tenantId") or "")
    if not tenant_id:
        raise XeroWebhookError("The webhook body names no tenant.")
    job = await service.handle_webhook(tenant_id=tenant_id)
    return {"status": "accepted", "job_id": job.id, "kind": job.kind.value}
