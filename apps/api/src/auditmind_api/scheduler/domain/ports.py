"""Ports — the boundary the scheduler service talks to.

The scheduler never imports the Xero or Accounting contexts: each job
source is a port, implemented by adapters in the composition root
(``auditmind_api.composition.scheduler_wiring``). The retention runner is
also a port — its implementation shells out to ``scripts/
retention_enforce.py``, which is the only thing that may delete expired
audit events (it connects under the maintenance role).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from auditmind_api.scheduler.domain.entities import (
    ScheduledJobView,
    SchedulerRun,
    SchedulerRunKind,
    SchedulerRunStatus,
)


@dataclass(frozen=True)
class JobOutcome:
    """One due job's outcome, as reported by a runner adapter."""

    job_id: str
    engagement_id: str
    kind: SchedulerRunKind
    status: SchedulerRunStatus
    detail: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class RetentionOutcome:
    """One retention pass's outcome, as reported by the retention runner."""

    succeeded: bool
    detail: str
    error: str | None = None


class DueJobRunner(Protocol):
    """Runs the due jobs of one source (Xero, or QuickBooks+MYOB)."""

    @property
    def source(self) -> str: ...

    async def run_due(
        self, *, actor_id: str, now: datetime, engagement_id: str | None = None
    ) -> list[JobOutcome]: ...


class RetentionRunner(Protocol):
    """Runs one retention enforcement pass (``--apply``)."""

    async def run(self) -> RetentionOutcome: ...


class JobReader(Protocol):
    """Lists the scheduled jobs of one source, for the jobs view."""

    @property
    def source(self) -> str: ...

    async def list_jobs(self, engagement_id: str) -> list[ScheduledJobView]: ...


class SchedulerRepository(Protocol):
    """Persistence for this context's own table (``scheduler.job_runs``)."""

    async def create_run(self, run: SchedulerRun) -> SchedulerRun: ...

    async def update_run(self, run: SchedulerRun) -> SchedulerRun: ...

    async def list_runs(self, *, engagement_id: str | None, limit: int) -> list[SchedulerRun]: ...

    async def latest_run(
        self, *, kind: SchedulerRunKind, engagement_id: str | None
    ) -> SchedulerRun | None: ...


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
