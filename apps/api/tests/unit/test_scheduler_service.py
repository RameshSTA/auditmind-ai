"""Service tests for the Scheduler context — one pass records every
outcome, a failing runner never kills the pass, and retention runs only
when due (weekly) with its synthetic job view.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from auditmind_api.scheduler.application.services import SchedulerService
from auditmind_api.scheduler.domain.entities import (
    RETENTION_INTERVAL_HOURS,
    SCHEDULER_ACTOR_ID,
    ScheduledJobView,
    SchedulerRun,
    SchedulerRunKind,
    SchedulerRunStatus,
)
from auditmind_api.scheduler.domain.ports import JobOutcome, RetentionOutcome

NOW = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
ENGAGEMENT_ID = "00000000-0000-0000-0000-0000000000e1"


class FakeRepo:
    def __init__(self) -> None:
        self.runs: list[SchedulerRun] = []

    async def create_run(self, run: SchedulerRun) -> SchedulerRun:
        self.runs.append(run)
        return run

    async def update_run(self, run: SchedulerRun) -> SchedulerRun:
        for i, existing in enumerate(self.runs):
            if existing.id == run.id:
                self.runs[i] = run
        return run

    async def list_runs(self, *, engagement_id: str | None, limit: int) -> list[SchedulerRun]:
        return [
            r
            for r in self.runs
            if engagement_id is None or r.engagement_id in (engagement_id, None)
        ][:limit]

    async def latest_run(
        self, *, kind: SchedulerRunKind, engagement_id: str | None
    ) -> SchedulerRun | None:
        matches = [r for r in self.runs if r.kind is kind and r.engagement_id == engagement_id]
        return matches[-1] if matches else None


class FakeRunner:
    def __init__(
        self, *, source: str, outcomes: list[JobOutcome] | None = None, fail: str | None = None
    ) -> None:
        self._source = source
        self._outcomes = outcomes or []
        self._fail = fail
        self.calls = 0

    @property
    def source(self) -> str:
        return self._source

    async def run_due(
        self, *, actor_id: str, now: datetime, engagement_id: str | None = None
    ) -> list[JobOutcome]:
        self.calls += 1
        if self._fail is not None:
            raise RuntimeError(self._fail)
        return self._outcomes


class FakeReader:
    def __init__(self, *, source: str, jobs: list[ScheduledJobView]) -> None:
        self._source = source
        self._jobs = jobs

    @property
    def source(self) -> str:
        return self._source

    async def list_jobs(self, engagement_id: str) -> list[ScheduledJobView]:
        return self._jobs


class FakeRetentionRunner:
    def __init__(self, *, succeed: bool = True) -> None:
        self.succeed = succeed
        self.calls = 0

    async def run(self) -> RetentionOutcome:
        self.calls += 1
        if self.succeed:
            return RetentionOutcome(succeeded=True, detail="deleted 0 events")
        return RetentionOutcome(succeeded=False, detail="failed", error="boom")


def _job_view(source: str) -> ScheduledJobView:
    return ScheduledJobView(
        source=source,
        job_id="job-1",
        engagement_id=ENGAGEMENT_ID,
        kind="sync",
        interval_hours=24,
        status="pending",
        next_run_at=NOW + timedelta(hours=24),
        retry_count=0,
        next_attempt_at=None,
        last_error=None,
        last_run_at=None,
    )


def _service(
    repo: FakeRepo,
    *,
    runners: list[Any] | None = None,
    readers: list[Any] | None = None,
    retention: FakeRetentionRunner | None = None,
    audit: FakeAuditRecorder | None = None,
) -> SchedulerService:
    return SchedulerService(
        repository=repo,  # type: ignore[arg-type]
        runners=runners or [],
        readers=readers or [],
        retention_runner=retention,
        audit_recorder=audit,
    )


class FakeAuditRecorder:
    """Captures the audit events the service records, in the shape the
    ``AuditTrailRecorder`` port requires."""

    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


async def test_run_due_records_each_outcome_and_retention() -> None:
    repo = FakeRepo()
    outcome = JobOutcome(
        job_id="job-1",
        engagement_id=ENGAGEMENT_ID,
        kind=SchedulerRunKind.XERO_SYNC,
        status=SchedulerRunStatus.SUCCEEDED,
        detail="sync completed",
    )
    service = _service(
        repo,
        runners=[FakeRunner(source="xero", outcomes=[outcome])],
        retention=FakeRetentionRunner(),
    )
    result = await service.run_due(now=NOW)
    assert len(result.outcomes) == 1
    assert result.retention_run is not None
    assert result.retention_run.status is SchedulerRunStatus.SUCCEEDED
    kinds = [r.kind for r in repo.runs]
    assert SchedulerRunKind.XERO_SYNC in kinds
    assert SchedulerRunKind.RETENTION in kinds


async def test_failing_runner_does_not_kill_the_pass() -> None:
    repo = FakeRepo()
    outcome = JobOutcome(
        job_id="job-2",
        engagement_id=ENGAGEMENT_ID,
        kind=SchedulerRunKind.QUICKBOOKS_SYNC,
        status=SchedulerRunStatus.SUCCEEDED,
        detail="quickbooks sync completed",
    )
    failing = FakeRunner(source="xero", fail="database is down")
    working = FakeRunner(source="accounting", outcomes=[outcome])
    service = _service(repo, runners=[failing, working])
    result = await service.run_due(now=NOW)
    assert failing.calls == 1
    assert working.calls == 1
    assert len(result.outcomes) == 1
    failed_runs = [r for r in repo.runs if r.status is SchedulerRunStatus.FAILED]
    assert len(failed_runs) == 1
    assert "xero" in (failed_runs[0].detail or "")


async def test_retention_runs_only_when_due() -> None:
    repo = FakeRepo()
    retention = FakeRetentionRunner()
    service = _service(repo, retention=retention)
    # Never run: due immediately.
    result = await service.run_due(now=NOW)
    assert retention.calls == 1
    assert result.retention_run is not None
    # One hour later: not due (168h interval).
    result = await service.run_due(now=NOW + timedelta(hours=1))
    assert retention.calls == 1
    assert result.retention_run is None
    # Eight days later: due again.
    result = await service.run_due(now=NOW + timedelta(days=8))
    assert retention.calls == 2
    assert result.retention_run is not None


async def test_pass_stamps_runs_with_the_injected_clock() -> None:
    """Regression: run_due(now=...) must stamp every run row with that clock,
    never the wall clock — otherwise the retention due-check (last
    finished_at + 168h) compares a real timestamp against an injected one
    and a due run is skipped (or an early one fires)."""
    repo = FakeRepo()
    retention = FakeRetentionRunner()
    service = _service(repo, retention=retention)
    result = await service.run_due(now=NOW)
    assert result.retention_run is not None
    assert result.retention_run.started_at == NOW
    assert result.retention_run.finished_at == NOW


async def test_retention_failure_is_recorded_not_swallowed() -> None:
    repo = FakeRepo()
    service = _service(repo, retention=FakeRetentionRunner(succeed=False))
    result = await service.run_due(now=NOW)
    assert result.retention_run is not None
    assert result.retention_run.status is SchedulerRunStatus.FAILED
    assert result.retention_run.error == "boom"


async def test_list_jobs_aggregates_readers_plus_synthetic_retention() -> None:
    repo = FakeRepo()
    service = _service(
        repo,
        readers=[FakeReader(source="xero", jobs=[_job_view("xero")])],
    )
    jobs = await service.list_jobs(ENGAGEMENT_ID)
    assert [j.source for j in jobs] == ["xero", "retention"]
    retention = jobs[1]
    assert retention.kind == "retention"
    assert retention.interval_hours == RETENTION_INTERVAL_HOURS
    assert retention.status == "pending"
    assert retention.next_run_at is not None
    assert retention.next_run_at > NOW


async def test_manual_run_due_is_audited() -> None:
    """FIX 5: a manual run-due — triggered by a real user through the
    endpoint — records one ``scheduler.run_due_triggered`` audit event
    (actor + engagement) before the pass runs."""
    repo = FakeRepo()
    audit = FakeAuditRecorder()
    service = _service(repo, retention=FakeRetentionRunner(), audit=audit)
    result = await service.run_due(actor_id="user-1", now=NOW, engagement_id=ENGAGEMENT_ID)
    assert result.retention_run is not None
    assert len(audit.events) == 1
    event = audit.events[0]
    assert event["action"] == "scheduler.run_due_triggered"
    assert event["actor_id"] == "user-1"
    assert event["engagement_id"] == ENGAGEMENT_ID
    assert event["subject_type"] == "engagement"
    assert event["subject_id"] == ENGAGEMENT_ID
    assert event["after_state"] == {"trigger": "manual"}
    assert SCHEDULER_ACTOR_ID != "user-1"


async def test_unattended_run_due_is_not_audited_as_manual() -> None:
    """The unattended CLI pass runs as the system scheduler actor (the
    ``actor_id`` default) — it is not a manual trigger, so no
    ``scheduler.run_due_triggered`` event is recorded for it."""
    repo = FakeRepo()
    audit = FakeAuditRecorder()
    service = _service(repo, audit=audit)
    await service.run_due(now=NOW, engagement_id=ENGAGEMENT_ID)
    assert audit.events == []


async def test_manual_run_due_without_engagement_is_not_audited() -> None:
    """An audit event needs an engagement to attribute it to: a manual
    run-due with no engagement scope records no event (the run itself
    still executes)."""
    repo = FakeRepo()
    audit = FakeAuditRecorder()
    service = _service(repo, audit=audit)
    await service.run_due(actor_id="user-1", now=NOW, engagement_id=None)
    assert audit.events == []
