"""Domain entities for the Scheduler context.

The scheduler is the wiring, not a new queue: the job tables that already
exist (``xero_sync.sync_jobs``, ``accounting_sync.sync_jobs``) stay the
queues, and this context owns only the *run history* of the scheduler
itself — one row per scheduled-job outcome, plus the retention job's
synthetic schedule. A scheduled job is "scheduled" only because a real
entry point (``scripts/run_scheduler.py``, driven by launchd or cron — see
``docs/scheduled-jobs-quickbooks-myob-wave-c.md``) actually executes the
due jobs; nothing here claims a schedule that does not run.

The retention job has no row in any job table — retention is enforced by a
separate script under a separate database role (the application role
deliberately has no DELETE grant on ``audit_trail.events``). Its schedule
is therefore synthetic: interval 168h, next run = last successful retention
run + 168h (or now + 168h when it has never run), derived from this
context's own run history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

#: The system actor the scheduler runs as (audit events from scheduled runs
#: carry this actor — a scheduled run is not a human's action).
SCHEDULER_ACTOR_ID = "00000000-0000-0000-0000-0000000000a1"

#: Retention runs weekly (168h), per the retention script's own schedule
#: (Sundays 03:00 in the example cron; the scheduler entry point runs
#: hourly and executes retention only when it is due).
RETENTION_INTERVAL_HOURS = 24 * 7


class SchedulerRunKind(str, Enum):
    XERO_SYNC = "xero_sync"
    XERO_MONITORING = "xero_monitoring"
    XERO_DIGEST = "xero_digest"
    QUICKBOOKS_SYNC = "quickbooks_sync"
    QUICKBOOKS_DIGEST = "quickbooks_digest"
    MYOB_SYNC = "myob_sync"
    MYOB_DIGEST = "myob_digest"
    RETENTION = "retention"


class SchedulerRunStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    # The job failed this attempt but is scheduled for a retry (exponential
    # backoff) — not a terminal failure; the job row carries the retry count
    # and next attempt time.
    RETRYING = "retrying"
    FAILED = "failed"


@dataclass(frozen=True)
class SchedulerRun:
    """One recorded outcome of the scheduler entry point: which scheduled
    job ran, when, what happened, and the error when it failed. This is the
    run-history view the frontend shows. ``engagement_id`` is None only for
    the retention job, which enforces retention for every engagement in one
    pass."""

    id: str
    kind: SchedulerRunKind
    engagement_id: str | None
    job_id: str | None
    status: SchedulerRunStatus
    detail: str | None = None
    error: str | None = None
    next_run_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def duration_ms(self) -> int | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return int((self.finished_at - self.started_at).total_seconds() * 1000)


@dataclass(frozen=True)
class ScheduledJobView:
    """One scheduled job, as the run-history view shows it — aggregated
    across the real job tables (Xero, QuickBooks, MYOB) plus the synthetic
    retention job. ``source`` names the table the job lives in (or
    ``retention`` for the synthetic one); it is never a claim about a
    scheduler that does not exist."""

    source: str
    job_id: str | None
    engagement_id: str
    kind: str
    interval_hours: int
    status: str
    next_run_at: datetime | None
    retry_count: int
    next_attempt_at: datetime | None
    last_error: str | None
    last_run_at: datetime | None
