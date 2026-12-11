"""HTTP routes for the Scheduler context.

The run-history view: scheduled jobs (aggregated across the real job
tables plus the synthetic retention job) and the recorded runs of the
scheduler entry point. Each route re-checks engagement membership (and
role, where the action writes) against the database, never from the JWT —
the same gate every other context uses.

``POST .../scheduler/run-due`` is the endpoint the deployment's launchd
job / cron calls (see ``docs/scheduled-jobs-quickbooks-myob-wave-c.md``):
it executes one scheduler pass for this engagement. It is a normal
authenticated route — the launchd job must present a service credential,
not an anonymous call; the CLI (``scripts/run_scheduler.py``) is the
unattended entry point and runs in-process instead.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.scheduler.application.services import SchedulerService
from auditmind_api.scheduler.domain.entities import ScheduledJobView, SchedulerRun
from auditmind_api.scheduler.interface.dependencies import get_scheduler_service
from auditmind_api.shared.roles import CAN_AUTHOR_FINDINGS, CAN_READ_FINDINGS

router = APIRouter(tags=["scheduler"])


def _job_response(job: ScheduledJobView) -> dict[str, object]:
    return {
        "source": job.source,
        "job_id": job.job_id,
        "engagement_id": job.engagement_id,
        "kind": job.kind,
        "interval_hours": job.interval_hours,
        "status": job.status,
        "next_run_at": job.next_run_at.isoformat() if job.next_run_at else None,
        "retry_count": job.retry_count,
        "next_attempt_at": (job.next_attempt_at.isoformat() if job.next_attempt_at else None),
        "last_error": job.last_error,
        "last_run_at": job.last_run_at.isoformat() if job.last_run_at else None,
    }


def _run_response(run: SchedulerRun) -> dict[str, object]:
    return {
        "id": run.id,
        "kind": run.kind.value,
        "engagement_id": run.engagement_id,
        "job_id": run.job_id,
        "status": run.status.value,
        "detail": run.detail,
        "error": run.error,
        "next_run_at": run.next_run_at.isoformat() if run.next_run_at else None,
        "duration_ms": run.duration_ms,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


@router.get("/v1/engagements/{engagement_id}/scheduler/jobs")
async def list_scheduled_jobs(
    engagement_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: SchedulerService = Depends(get_scheduler_service),
) -> dict[str, object]:
    """Every scheduled job for the engagement — Xero sync (24h) and digest
    (168h), QuickBooks and MYOB sync (24h) and digest (168h), and retention
    (168h) — with status, next run and last error. A job appears here only
    when its job-table row exists: nothing claims to be scheduled when it
    is not."""
    jobs = await service.list_jobs(membership.engagement_id)
    return {"jobs": [_job_response(job) for job in jobs]}


@router.get("/v1/engagements/{engagement_id}/scheduler/runs")
async def list_scheduler_runs(
    engagement_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    service: SchedulerService = Depends(get_scheduler_service),
) -> dict[str, object]:
    """The scheduler's run history for the engagement (newest first),
    including the global retention runs."""
    runs = await service.list_runs(engagement_id=membership.engagement_id, limit=limit)
    return {"runs": [_run_response(run) for run in runs]}


@router.post("/v1/engagements/{engagement_id}/scheduler/run-due")
async def run_due_scheduled_jobs(
    engagement_id: str,
    user: User = Depends(get_current_db_user),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    service: SchedulerService = Depends(get_scheduler_service),
) -> dict[str, object]:
    """Executes one scheduler pass for this engagement: due jobs from every
    wired runner, then retention when it is due. Every outcome is recorded
    in the run history. The launchd job / cron the deployment wires calls
    this endpoint (authenticated) or runs the CLI instead. A manual trigger
    through this endpoint is also recorded in the append-only audit trail
    as ``scheduler.run_due_triggered`` (actor + engagement) — the
    unattended CLI pass, which runs as the system scheduler actor, is not
    audited as a manual trigger."""
    result = await service.run_due(actor_id=str(user.id), engagement_id=membership.engagement_id)
    return {
        "outcomes": [
            {
                "job_id": o.job_id,
                "engagement_id": o.engagement_id,
                "kind": o.kind.value,
                "status": o.status.value,
                "detail": o.detail,
                "error": o.error,
            }
            for o in result.outcomes
        ],
        "retention_run": (_run_response(result.retention_run) if result.retention_run else None),
    }
