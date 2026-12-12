"""FastAPI dependencies wiring the Scheduler context into the request
lifecycle.

This factory builds the service *without* runners or readers: this context
may not import the Xero or Accounting contexts, and import-linter follows
the transitive path, so no module in here may even import the
composition-root module that builds them. The wired service comes from the
application factory — ``main.py`` overrides this dependency with the
composition root's ``build_scheduler_service`` (see
``auditmind_api.composition.scheduler_wiring``). A service built by this
factory lists only the synthetic retention job and runs no due jobs —
instead of silently claiming schedules it cannot execute.
"""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.scheduler.application.services import SchedulerService
from auditmind_api.scheduler.infrastructure.repository import (
    PostgresSchedulerRepository,
)
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session


def get_scheduler_service(
    session: AsyncSession = Depends(get_db_session),
) -> SchedulerService:
    """Builds the service with no runners, no readers and no retention
    runner — see the module docstring; the application factory wires them.
    The audit recorder *is* wired here: a manual run-due through even this
    unwired service was still triggered by a real user, and that trigger
    belongs in the audit trail."""
    return SchedulerService(
        repository=PostgresSchedulerRepository(session),
        runners=[],
        readers=[],
        retention_runner=None,
        audit_recorder=PostgresAuditTrailRecorder(session),
    )
