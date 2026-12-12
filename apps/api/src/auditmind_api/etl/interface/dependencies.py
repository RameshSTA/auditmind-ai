"""FastAPI dependencies wiring the ETL context into the request lifecycle."""

from __future__ import annotations

from typing import Any

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.etl.application.services import EtlService
from auditmind_api.etl.infrastructure.repository import (
    PostgresEtlRepository,
    PostgresEtlSource,
)
from auditmind_api.etl.sql import SqlFileStore
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.outbox import add_event


def get_etl_service(
    session: AsyncSession = Depends(get_db_session),
) -> EtlService:
    return EtlService(
        repository=PostgresEtlRepository(session),
        sql_store=SqlFileStore(),
        source=PostgresEtlSource(session),
        audit_recorder=PostgresAuditTrailRecorder(session),
    )


def get_audit_recorder(
    session: AsyncSession = Depends(get_db_session),
) -> PostgresAuditTrailRecorder:
    return PostgresAuditTrailRecorder(session)


# --- Background execution of queued runs -----------------------------------------------------

ETL_QUEUE = "etl"


async def enqueue_etl_run(*, run_id: str, engagement_id: str, user_id: str) -> None:
    """Records a durable job for ``scripts/run_worker.py``. ``dedupe_key`` is the run id, so a
    repeated enqueue never queues the same run twice while it is still open."""
    from auditmind_api.shared.jobs import get_job_queue

    await get_job_queue().enqueue(
        ETL_QUEUE,
        {"run_id": run_id, "engagement_id": engagement_id, "user_id": user_id},
        max_attempts=3,
        dedupe_key=run_id,
    )


async def handle_etl_queue_job(job: Any) -> None:
    """Worker-side handler: runs one queued pipeline on a fresh session, bound to the same RLS
    user context as the request that queued it, and commits the outcome. A pipeline that fails
    is recorded on the run row (status ``failed``), not raised; only an unexpected crash is
    raised, so the queue retries it (the run is safe to execute again)."""
    from auditmind_api.shared.database import get_session_factory, set_rls_user_context
    from auditmind_api.shared.jobs import PermanentJobError

    try:
        run_id = str(job.payload["run_id"])
        engagement_id = str(job.payload["engagement_id"])
        user_id = str(job.payload["user_id"])
    except KeyError as exc:
        raise PermanentJobError(f"missing payload field {exc}") from exc
    async with get_session_factory()() as session:
        await set_rls_user_context(session, user_id=user_id)
        service = EtlService(
            repository=PostgresEtlRepository(session),
            sql_store=SqlFileStore(),
            source=PostgresEtlSource(session),
            audit_recorder=PostgresAuditTrailRecorder(session),
        )
        run = await service.execute_queued_run(
            run_id, engagement_id=engagement_id, actor_id=user_id
        )
        # Same transaction as the run's result: the event exists only if the result committed.
        await add_event(
            session,
            "etl.run_finished",
            {"run_id": run.id, "engagement_id": engagement_id, "status": run.status.value},
        )
        await session.commit()
