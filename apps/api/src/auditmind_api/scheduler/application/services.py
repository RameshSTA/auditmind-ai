"""Application service for the Scheduler context.

One pass (``run_due``) does three things, in order, each recorded as a
``SchedulerRun`` row so the run-history view can show it:

1. Every due job from every wired runner (Xero sync/digest, QuickBooks and
   MYOB sync/digest — the job tables are the queues; the runners execute
   them with their own retry/backoff rules).
2. Retention, but only when it is due: last successful retention run + 168h
   (or immediately when it has never run). Retention runs under the
   maintenance role via the runner — this service never deletes anything
   itself, and the application role could not even if it tried.
3. Nothing else. A failure in one runner never kills the pass: the failure
   is recorded with its error and the pass continues.

``list_jobs`` aggregates the real job tables (via the readers) plus the
synthetic retention job, so the frontend shows every schedule — sync every
24h, digest every 168h, retention every 168h — with its next run and last
error. A job with no runner wired is not shown as scheduled: a reader with
no jobs returns no rows, and the retention job shows ``never_run`` until
its first recorded run.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from auditmind_api.scheduler.domain.entities import (
    RETENTION_INTERVAL_HOURS,
    SCHEDULER_ACTOR_ID,
    ScheduledJobView,
    SchedulerRun,
    SchedulerRunKind,
    SchedulerRunStatus,
)
from auditmind_api.scheduler.domain.ports import (
    AuditTrailRecorder,
    DueJobRunner,
    JobOutcome,
    JobReader,
    RetentionRunner,
    SchedulerRepository,
)


def utcnow() -> datetime:
    from datetime import UTC

    return datetime.now(UTC)


@dataclass(frozen=True)
class SchedulerPassResult:
    outcomes: list[JobOutcome]
    retention_run: SchedulerRun | None


class SchedulerService:
    """The scheduler entry point's brain: due jobs + retention, recorded."""

    def __init__(
        self,
        *,
        repository: SchedulerRepository,
        runners: list[DueJobRunner],
        readers: list[JobReader],
        retention_runner: RetentionRunner | None,
        audit_recorder: AuditTrailRecorder | None = None,
    ) -> None:
        self._repository = repository
        self._runners = runners
        self._readers = readers
        self._retention_runner = retention_runner
        # Optional for the same backward-compatibility reason as
        # IdentityService's recorder: a manual run-due is audited when a
        # recorder is wired (the composition root and the interface factory
        # both wire the real one); without it the pass still runs but leaves
        # no trail.
        self._audit = audit_recorder

    async def list_jobs(self, engagement_id: str) -> list[ScheduledJobView]:
        jobs: list[ScheduledJobView] = []
        for reader in self._readers:
            jobs.extend(await reader.list_jobs(engagement_id))
        jobs.append(await self._retention_job_view(engagement_id))
        return jobs

    async def list_runs(self, *, engagement_id: str | None, limit: int) -> list[SchedulerRun]:
        return await self._repository.list_runs(engagement_id=engagement_id, limit=limit)

    async def run_due(
        self,
        *,
        actor_id: str = SCHEDULER_ACTOR_ID,
        now: datetime | None = None,
        engagement_id: str | None = None,
    ) -> SchedulerPassResult:
        """One scheduler pass: due jobs from every runner, then retention
        when due. Every outcome is recorded as a run row; a runner failure
        is recorded too, and never stops the pass. A *manual* run-due — a
        real user triggering the endpoint, as opposed to the unattended CLI
        pass that runs as the system scheduler actor — is also recorded in
        the append-only audit trail as ``scheduler.run_due_triggered``
        (actor + engagement), so a later auditor can tell who kicked the
        pass off and when."""
        current = now or utcnow()
        if self._audit is not None and engagement_id is not None and actor_id != SCHEDULER_ACTOR_ID:
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=actor_id,
                action="scheduler.run_due_triggered",
                subject_type="engagement",
                subject_id=engagement_id,
                before_state=None,
                after_state={"trigger": "manual"},
            )
        outcomes: list[JobOutcome] = []
        for runner in self._runners:
            try:
                runner_outcomes = await runner.run_due(
                    actor_id=actor_id, now=current, engagement_id=engagement_id
                )
            except Exception as exc:  # noqa: BLE001 — one runner must not kill the pass
                # The run row's kind is the runner's first job kind (the
                # detail names the runner, so the row is never misleading
                # about which source failed).
                kind = (
                    SchedulerRunKind.XERO_SYNC
                    if runner.source == "xero"
                    else SchedulerRunKind.QUICKBOOKS_SYNC
                )
                await self._repository.create_run(
                    SchedulerRun(
                        id=str(uuid.uuid4()),
                        kind=kind,
                        engagement_id=engagement_id,
                        job_id=None,
                        status=SchedulerRunStatus.FAILED,
                        detail=f"Runner {runner.source} failed before returning outcomes.",
                        error=str(exc),
                        started_at=current,
                        finished_at=current,
                    )
                )
                continue
            for outcome in runner_outcomes:
                outcomes.append(outcome)
                await self._repository.create_run(
                    SchedulerRun(
                        id=str(uuid.uuid4()),
                        kind=outcome.kind,
                        engagement_id=outcome.engagement_id,
                        job_id=outcome.job_id,
                        status=outcome.status,
                        detail=outcome.detail,
                        error=outcome.error,
                        started_at=current,
                        finished_at=current,
                    )
                )
        retention_run = await self._run_retention_if_due(actor_id=actor_id, now=current)
        return SchedulerPassResult(outcomes=outcomes, retention_run=retention_run)

    async def _run_retention_if_due(self, *, actor_id: str, now: datetime) -> SchedulerRun | None:
        if self._retention_runner is None:
            return None
        latest = await self._repository.latest_run(
            kind=SchedulerRunKind.RETENTION, engagement_id=None
        )
        if (
            latest is not None
            and latest.status is SchedulerRunStatus.SUCCEEDED
            and latest.finished_at is not None
            and latest.finished_at + timedelta(hours=RETENTION_INTERVAL_HOURS) > now
        ):
            return None  # not due yet
        started = now
        try:
            outcome = await self._retention_runner.run()
        except Exception as exc:  # noqa: BLE001 — a failed retention pass is recorded
            run = await self._repository.create_run(
                SchedulerRun(
                    id=str(uuid.uuid4()),
                    kind=SchedulerRunKind.RETENTION,
                    engagement_id=None,
                    job_id=None,
                    status=SchedulerRunStatus.FAILED,
                    detail="Retention enforcement failed.",
                    error=str(exc),
                    next_run_at=now + timedelta(hours=RETENTION_INTERVAL_HOURS),
                    started_at=started,
                    finished_at=now,
                )
            )
            return run
        status = SchedulerRunStatus.SUCCEEDED if outcome.succeeded else SchedulerRunStatus.FAILED
        run = await self._repository.create_run(
            SchedulerRun(
                id=str(uuid.uuid4()),
                kind=SchedulerRunKind.RETENTION,
                engagement_id=None,
                job_id=None,
                status=status,
                detail=outcome.detail,
                error=outcome.error,
                next_run_at=now + timedelta(hours=RETENTION_INTERVAL_HOURS),
                started_at=started,
                finished_at=now,
            )
        )
        return run

    async def _retention_job_view(self, engagement_id: str) -> ScheduledJobView:
        latest = await self._repository.latest_run(
            kind=SchedulerRunKind.RETENTION, engagement_id=None
        )
        now = utcnow()
        if latest is None:
            return ScheduledJobView(
                source="retention",
                job_id=None,
                engagement_id=engagement_id,
                kind="retention",
                interval_hours=RETENTION_INTERVAL_HOURS,
                status="pending",
                next_run_at=now + timedelta(hours=RETENTION_INTERVAL_HOURS),
                retry_count=0,
                next_attempt_at=None,
                last_error=None,
                last_run_at=None,
            )
        next_run = (
            latest.next_run_at
            if latest.next_run_at is not None
            else (latest.finished_at or now) + timedelta(hours=RETENTION_INTERVAL_HOURS)
        )
        return ScheduledJobView(
            source="retention",
            job_id=None,
            engagement_id=engagement_id,
            kind="retention",
            interval_hours=RETENTION_INTERVAL_HOURS,
            status=("failed" if latest.status is SchedulerRunStatus.FAILED else "pending"),
            next_run_at=next_run,
            retry_count=0,
            next_attempt_at=None,
            last_error=latest.error,
            last_run_at=latest.finished_at,
        )
