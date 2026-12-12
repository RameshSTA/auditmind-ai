"""Durable background jobs: take slow work out of the request.

A request that has to wait for a 30 second import, a re-embedding run or a report render holds a
connection and a worker the whole time, and loses the work if the process restarts. Instead the
request records a *job* and returns, and a worker picks it up.

Guarantees (at-least-once, so handlers must be idempotent):

* A job is stored before the request returns; a crash never loses it.
* A worker *claims* a job with a lease. If the worker dies, the lease expires and another worker
  claims the job again.
* A failing job is retried with exponential backoff and jitter, up to ``max_attempts``, then moved
  to ``dead`` (kept for inspection, never retried automatically).
* ``dedupe_key`` stops the same logical job being queued twice while one is still waiting or
  running.

Two implementations sit behind the :class:`JobQueue` port: :class:`PostgresJobQueue` (production;
``FOR UPDATE SKIP LOCKED`` so workers never block each other) and :class:`InMemoryJobQueue` (tests
and single-process local use).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from auditmind_api.shared.resilience import RetryPolicy, backoff_delay

logger = structlog.get_logger(__name__)


class PermanentJobError(Exception):
    """Raise from a handler when retrying cannot help (bad payload, missing record). The job goes
    straight to ``dead`` instead of burning its remaining attempts."""


@dataclass(frozen=True, slots=True)
class Job:
    id: str
    queue: str
    payload: dict[str, Any]
    attempts: int  # including the current one
    max_attempts: int


class JobQueue(Protocol):
    async def enqueue(
        self,
        queue: str,
        payload: dict[str, Any],
        *,
        run_at: datetime | None = None,
        max_attempts: int = 5,
        dedupe_key: str | None = None,
    ) -> str | None:
        """Stores a job. Returns its id, or ``None`` if ``dedupe_key`` matched a job that is
        still queued or running."""
        ...

    async def claim(self, queue: str, *, worker_id: str, lease_seconds: float) -> Job | None: ...

    async def complete(self, job_id: str) -> None: ...

    async def fail(
        self, job_id: str, error: str, *, retry_in_seconds: float, permanent: bool = False
    ) -> bool:
        """Records a failure. Returns ``True`` if the job will be retried, ``False`` if dead."""
        ...


# ------------------------------------------------------------------------------- in-memory


@dataclass(slots=True)
class _Row:
    id: str
    queue: str
    payload: dict[str, Any]
    max_attempts: int
    dedupe_key: str | None
    run_at: datetime
    created_at: datetime
    state: str = "queued"  # queued | running | done | dead
    attempts: int = 0
    locked_until: datetime | None = None
    last_error: str | None = None


@dataclass
class InMemoryJobQueue:
    """Single-process queue with the same semantics as the Postgres one."""

    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    rows: dict[str, _Row] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def enqueue(
        self,
        queue: str,
        payload: dict[str, Any],
        *,
        run_at: datetime | None = None,
        max_attempts: int = 5,
        dedupe_key: str | None = None,
    ) -> str | None:
        async with self._lock:
            if dedupe_key is not None and any(
                r.queue == queue and r.dedupe_key == dedupe_key and r.state in ("queued", "running")
                for r in self.rows.values()
            ):
                return None
            now = self.clock()
            row = _Row(
                id=str(uuid.uuid4()),
                queue=queue,
                payload=payload,
                max_attempts=max_attempts,
                dedupe_key=dedupe_key,
                run_at=run_at or now,
                created_at=now,
            )
            self.rows[row.id] = row
            return row.id

    async def claim(self, queue: str, *, worker_id: str, lease_seconds: float) -> Job | None:
        async with self._lock:
            now = self.clock()
            for row in self.rows.values():  # a lease that expired with no attempts left is dead
                if (
                    row.queue == queue
                    and row.state == "running"
                    and row.locked_until is not None
                    and row.locked_until < now
                    and row.attempts >= row.max_attempts
                ):
                    row.state, row.last_error = "dead", "lease expired after the last attempt"
            candidates = [
                r
                for r in self.rows.values()
                if r.queue == queue
                and (
                    (r.state == "queued" and r.run_at <= now)
                    or (
                        r.state == "running" and r.locked_until is not None and r.locked_until < now
                    )
                )
            ]
            if not candidates:
                return None
            row = min(candidates, key=lambda r: (r.run_at, r.created_at))
            row.state = "running"
            row.attempts += 1
            row.locked_until = now + timedelta(seconds=lease_seconds)
            return Job(row.id, row.queue, dict(row.payload), row.attempts, row.max_attempts)

    async def complete(self, job_id: str) -> None:
        async with self._lock:
            row = self.rows[job_id]
            row.state, row.locked_until = "done", None

    async def fail(
        self, job_id: str, error: str, *, retry_in_seconds: float, permanent: bool = False
    ) -> bool:
        async with self._lock:
            row = self.rows[job_id]
            row.last_error, row.locked_until = error, None
            if permanent or row.attempts >= row.max_attempts:
                row.state = "dead"
                return False
            row.state = "queued"
            row.run_at = self.clock() + timedelta(seconds=retry_in_seconds)
            return True


# --------------------------------------------------------------------------------- postgres


class PostgresJobQueue:
    """Queue in ``platform.jobs`` (migration ``fd200002ce01``). Every call is its own short
    transaction. ``claim`` uses ``FOR UPDATE SKIP LOCKED`` so any number of workers can poll the
    same queue without blocking or double-claiming."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = session_factory

    async def enqueue(
        self,
        queue: str,
        payload: dict[str, Any],
        *,
        run_at: datetime | None = None,
        max_attempts: int = 5,
        dedupe_key: str | None = None,
    ) -> str | None:
        async with self._factory.begin() as session:
            row = (
                await session.execute(
                    text(
                        "INSERT INTO platform.jobs "
                        "(queue, payload, max_attempts, dedupe_key, run_at) "
                        "VALUES (:queue, CAST(:payload AS jsonb), :max_attempts, :dedupe_key, "
                        "COALESCE(:run_at, now())) "
                        "ON CONFLICT (queue, dedupe_key) WHERE state IN ('queued', 'running') "
                        "DO NOTHING RETURNING id"
                    ),
                    {
                        "queue": queue,
                        "payload": json.dumps(payload),
                        "max_attempts": max_attempts,
                        "dedupe_key": dedupe_key,
                        "run_at": run_at,
                    },
                )
            ).first()
        return str(row.id) if row is not None else None

    async def claim(self, queue: str, *, worker_id: str, lease_seconds: float) -> Job | None:
        async with self._factory.begin() as session:
            await session.execute(
                text(
                    "UPDATE platform.jobs SET state = 'dead', "
                    "last_error = 'lease expired after the last attempt', "
                    "locked_by = NULL, locked_until = NULL "
                    "WHERE queue = :queue AND state = 'running' AND locked_until < now() "
                    "AND attempts >= max_attempts"
                ),
                {"queue": queue},
            )
            row = (
                await session.execute(
                    text(
                        "UPDATE platform.jobs SET state = 'running', attempts = attempts + 1, "
                        "locked_by = :worker, "
                        "locked_until = now() + make_interval(secs => :lease) "
                        "WHERE id = ("
                        "SELECT id FROM platform.jobs WHERE queue = :queue AND ("
                        "(state = 'queued' AND run_at <= now()) OR "
                        "(state = 'running' AND locked_until < now())) "
                        "ORDER BY run_at, created_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
                        "RETURNING id, queue, payload, attempts, max_attempts"
                    ),
                    {"queue": queue, "worker": worker_id, "lease": float(lease_seconds)},
                )
            ).first()
        if row is None:
            return None
        payload = row.payload if isinstance(row.payload, dict) else json.loads(row.payload)
        return Job(str(row.id), row.queue, payload, row.attempts, row.max_attempts)

    async def complete(self, job_id: str) -> None:
        async with self._factory.begin() as session:
            await session.execute(
                text(
                    "UPDATE platform.jobs SET state = 'done', finished_at = now(), "
                    "locked_by = NULL, locked_until = NULL WHERE id = CAST(:id AS uuid)"
                ),
                {"id": job_id},
            )

    async def fail(
        self, job_id: str, error: str, *, retry_in_seconds: float, permanent: bool = False
    ) -> bool:
        async with self._factory.begin() as session:
            row = (
                await session.execute(
                    text(
                        "UPDATE platform.jobs SET "
                        "state = CASE WHEN :permanent OR attempts >= max_attempts "
                        "THEN 'dead' ELSE 'queued' END, "
                        "run_at = now() + make_interval(secs => :delay), "
                        "last_error = :error, locked_by = NULL, locked_until = NULL "
                        "WHERE id = CAST(:id AS uuid) RETURNING state"
                    ),
                    {
                        "id": job_id,
                        "error": error[:2000],
                        "delay": float(retry_in_seconds),
                        "permanent": permanent,
                    },
                )
            ).first()
        return row is not None and row.state == "queued"


# ----------------------------------------------------------------------------------- worker

JobHandler = Callable[[Job], Awaitable[None]]
_RETRY_POLICY = RetryPolicy(max_attempts=1_000, base_delay_seconds=2.0, max_delay_seconds=300.0)


async def process_one(
    queue: JobQueue,
    queue_name: str,
    handler: JobHandler,
    *,
    worker_id: str,
    lease_seconds: float = 300.0,
    rng: Callable[[], float] = lambda: 0.5,
) -> bool:
    """Claims and runs at most one job. Returns ``True`` if a job was processed (successfully or
    not), ``False`` if the queue had nothing ready."""
    job = await queue.claim(queue_name, worker_id=worker_id, lease_seconds=lease_seconds)
    if job is None:
        return False
    log = logger.bind(job_id=job.id, queue=job.queue, attempt=job.attempts)
    try:
        await handler(job)
    except PermanentJobError as exc:
        await queue.fail(job.id, str(exc), retry_in_seconds=0.0, permanent=True)
        log.error("job_dead", reason="permanent", error=str(exc))
    except Exception as exc:
        delay = backoff_delay(job.attempts, _RETRY_POLICY, rng)
        message = f"{type(exc).__name__}: {exc}"
        will_retry = await queue.fail(job.id, message, retry_in_seconds=delay)
        log.warning("job_failed", will_retry=will_retry, retry_in_seconds=round(delay, 1))
    else:
        await queue.complete(job.id)
        log.info("job_done")
    return True


async def run_worker(
    queue: JobQueue,
    queue_name: str,
    handler: JobHandler,
    *,
    worker_id: str | None = None,
    poll_interval_seconds: float = 1.0,
    lease_seconds: float = 300.0,
    stop: asyncio.Event | None = None,
) -> None:
    """Polls the queue until ``stop`` is set. When the queue is empty it sleeps; when it is busy
    it drains jobs back to back."""
    stop = stop or asyncio.Event()
    worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    logger.info("worker_started", queue=queue_name, worker_id=worker_id)
    while not stop.is_set():
        try:
            worked = await process_one(
                queue, queue_name, handler, worker_id=worker_id, lease_seconds=lease_seconds
            )
        except Exception:
            logger.error("worker_loop_error", exc_info=True)  # e.g. database briefly unreachable
            worked = False
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_interval_seconds)
            except TimeoutError:
                pass
    logger.info("worker_stopped", queue=queue_name, worker_id=worker_id)


def get_job_queue() -> JobQueue:
    """The process-wide Postgres queue (lazy, so importing this module never touches the DB)."""
    from auditmind_api.shared.database import get_session_factory

    return PostgresJobQueue(get_session_factory())
