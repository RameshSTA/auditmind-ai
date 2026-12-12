"""Composition root — wiring that spans bounded contexts.

This package sits *outside* every bounded context (and outside the
import-linter containers, exactly like ``auditmind_api.main``): it is the one
place allowed to know about two contexts at once, so it can adapt the Xero
and Accounting sync services to the Scheduler context's ports. No bounded
context imports this package's internals back, and nothing in here contains
business logic of its own — only adapters and factories.

The retention runner is the one adapter that shells out: it runs
``scripts/retention_enforce.py --apply`` as a subprocess, because the
application role deliberately has no DELETE grant on
``audit_trail.events`` and the script connects under the maintenance role.
The script's own exit code is the outcome — a non-zero exit (including
"no retention DSN configured") is a failed retention run, recorded in the
run history, never silently skipped.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.accounting_sync.application.services import AccountingSyncService
from auditmind_api.accounting_sync.domain.entities import JobStatus as AccountingJobStatus
from auditmind_api.accounting_sync.domain.entities import Provider as AccountingProvider
from auditmind_api.composition.accounting_risk_bridges import (
    build_accounting_sync_service,
)
from auditmind_api.composition.xero_risk_bridges import build_xero_sync_service
from auditmind_api.scheduler.application.services import SchedulerService
from auditmind_api.scheduler.domain.entities import (
    ScheduledJobView,
    SchedulerRunKind,
    SchedulerRunStatus,
)
from auditmind_api.scheduler.domain.ports import (
    JobOutcome,
    RetentionOutcome,
)
from auditmind_api.scheduler.infrastructure.repository import (
    PostgresSchedulerRepository,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.settings import Settings
from auditmind_api.xero_sync.application.services import XeroSyncService
from auditmind_api.xero_sync.domain.entities import JobStatus as XeroJobStatus

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent.parent
RETENTION_SCRIPT = REPO_ROOT / "scripts" / "retention_enforce.py"


def _map_status(status: Any) -> SchedulerRunStatus:
    """Maps a job outcome's status onto the scheduler's run status. A
    PENDING outcome means "failed this attempt, retry scheduled" — it is a
    retry, not a success and not yet a terminal failure."""
    value = status.value if hasattr(status, "value") else str(status)
    if value == "succeeded":
        return SchedulerRunStatus.SUCCEEDED
    if value == "failed":
        return SchedulerRunStatus.FAILED
    if value == "pending":
        return SchedulerRunStatus.RETRYING
    return SchedulerRunStatus.FAILED


class XeroDueJobRunner:
    """``DueJobRunner`` via ``XeroSyncService.run_due_jobs``."""

    source = "xero"

    def __init__(self, service: XeroSyncService) -> None:
        self._service = service

    async def run_due(
        self, *, actor_id: str, now: datetime, engagement_id: str | None = None
    ) -> list[JobOutcome]:
        outcomes = await self._service.run_due_jobs(
            actor_id=actor_id, now=now, engagement_id=engagement_id
        )
        kind_map = {
            "sync": SchedulerRunKind.XERO_SYNC,
            "monitoring": SchedulerRunKind.XERO_MONITORING,
            "digest": SchedulerRunKind.XERO_DIGEST,
        }
        return [
            JobOutcome(
                job_id=o.job_id,
                engagement_id=o.engagement_id,
                kind=kind_map[o.kind.value],
                status=_map_status(o.status),
                detail=o.detail,
                error=o.detail if o.status is XeroJobStatus.FAILED else None,
            )
            for o in outcomes
        ]


class AccountingDueJobRunner:
    """``DueJobRunner`` via ``AccountingSyncService.run_due_jobs``."""

    source = "accounting"

    def __init__(self, service: AccountingSyncService) -> None:
        self._service = service

    async def run_due(
        self, *, actor_id: str, now: datetime, engagement_id: str | None = None
    ) -> list[JobOutcome]:
        outcomes = await self._service.run_due_jobs(
            actor_id=actor_id, now=now, engagement_id=engagement_id
        )
        mapped: list[JobOutcome] = []
        for o in outcomes:
            prefix = "quickbooks" if o.provider is AccountingProvider.QUICKBOOKS else "myob"
            kind = SchedulerRunKind(f"{prefix}_{o.kind.value}")
            mapped.append(
                JobOutcome(
                    job_id=o.job_id,
                    engagement_id=o.engagement_id,
                    kind=kind,
                    status=_map_status(o.status),
                    detail=o.detail,
                    error=(o.detail if o.status is AccountingJobStatus.FAILED else None),
                )
            )
        return mapped


class XeroJobReader:
    """``JobReader`` via ``XeroSyncService.list_jobs``."""

    source = "xero"

    def __init__(self, service: XeroSyncService) -> None:
        self._service = service

    async def list_jobs(self, engagement_id: str) -> list[ScheduledJobView]:
        jobs = await self._service.list_jobs(engagement_id)
        return [
            ScheduledJobView(
                source="xero",
                job_id=job.id,
                engagement_id=job.engagement_id,
                kind=job.kind.value,
                interval_hours=job.interval_hours,
                status=job.status.value,
                next_run_at=job.next_run_at,
                retry_count=job.retry_count,
                next_attempt_at=job.next_attempt_at,
                last_error=job.last_error,
                last_run_at=job.last_run_at,
            )
            for job in jobs
        ]


class AccountingJobReader:
    """``JobReader`` via ``AccountingSyncService.list_jobs``."""

    source = "accounting"

    def __init__(self, service: AccountingSyncService) -> None:
        self._service = service

    async def list_jobs(self, engagement_id: str) -> list[ScheduledJobView]:
        jobs = await self._service.list_jobs(engagement_id)
        return [
            ScheduledJobView(
                source=job.provider.value,
                job_id=job.id,
                engagement_id=job.engagement_id,
                kind=job.kind.value,
                interval_hours=job.interval_hours,
                status=job.status.value,
                next_run_at=job.next_run_at,
                retry_count=job.retry_count,
                next_attempt_at=job.next_attempt_at,
                last_error=job.last_error,
                last_run_at=job.last_run_at,
            )
            for job in jobs
        ]


class SubprocessRetentionRunner:
    """``RetentionRunner`` via ``scripts/retention_enforce.py --apply``.

    The script refuses to run without ``AUDITMIND_RETENTION_DATABASE_URL``;
    this runner reports that as a failed retention run (with the missing
    variable named) instead of running anything half-configured.
    """

    async def run(self) -> RetentionOutcome:
        if not os.environ.get("AUDITMIND_RETENTION_DATABASE_URL"):
            return RetentionOutcome(
                succeeded=False,
                detail="Retention did not run.",
                error=(
                    "AUDITMIND_RETENTION_DATABASE_URL is not set — the "
                    "retention script needs the maintenance-role DSN. See "
                    "docs/scheduled-jobs-quickbooks-myob-wave-c.md."
                ),
            )
        if not RETENTION_SCRIPT.exists():
            return RetentionOutcome(
                succeeded=False,
                detail="Retention did not run.",
                error=f"Retention script not found: {RETENTION_SCRIPT}",
            )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(RETENTION_SCRIPT),
            "--apply",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        output = (stdout.decode(errors="replace") + stderr.decode(errors="replace")).strip()
        # The history view shows the tail, not a wall of per-engagement lines.
        tail = "\n".join(output.splitlines()[-5:]) if output else ""
        if process.returncode == 0:
            return RetentionOutcome(
                succeeded=True,
                detail=f"Retention enforcement completed. {tail}",
            )
        return RetentionOutcome(
            succeeded=False,
            detail="Retention enforcement failed.",
            error=tail or f"retention_enforce.py exited {process.returncode}",
        )


def build_scheduler_service(*, session: AsyncSession, settings: Settings) -> SchedulerService:
    """Builds the Scheduler service with its runners and readers wired."""
    xero_service = build_xero_sync_service(session=session, settings=settings)
    accounting_service = build_accounting_sync_service(session=session, settings=settings)
    return SchedulerService(
        repository=PostgresSchedulerRepository(session),
        runners=[
            XeroDueJobRunner(xero_service),
            AccountingDueJobRunner(accounting_service),
        ],
        readers=[
            XeroJobReader(xero_service),
            AccountingJobReader(accounting_service),
        ],
        retention_runner=SubprocessRetentionRunner(),
        audit_recorder=PostgresAuditTrailRecorder(session),
    )
