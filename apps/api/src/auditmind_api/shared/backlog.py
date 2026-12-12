"""Queue and outbox backlog as metrics, so Prometheus can alert on a stuck worker.

The worker process refreshes a snapshot from Postgres every few seconds
(:func:`run_backlog_reporter`); OpenTelemetry observable gauges read the latest snapshot when
they export. A database read failure keeps the previous snapshot and logs, so a brief outage
does not zero the gauges and hide a backlog.

Metrics:
* ``auditmind.jobs_backlog{queue,state}``: jobs per queue in ``queued``, ``running``, ``dead``.
* ``auditmind.jobs_oldest_queued_age_seconds{queue}``: age of the oldest runnable job.
* ``auditmind.outbox_unpublished``: outbox rows not yet published.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import structlog
from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = structlog.get_logger(__name__)


@dataclass
class BacklogSnapshot:
    jobs: dict[tuple[str, str], int] = field(default_factory=dict)
    oldest_queued_age: dict[str, float] = field(default_factory=dict)
    outbox_unpublished: int = 0


_snapshot = BacklogSnapshot()


def current_snapshot() -> BacklogSnapshot:
    return _snapshot


def _observe_jobs(_: CallbackOptions) -> list[Observation]:
    return [
        Observation(count, {"queue": queue, "state": state})
        for (queue, state), count in _snapshot.jobs.items()
    ]


def _observe_oldest(_: CallbackOptions) -> list[Observation]:
    return [
        Observation(age, {"queue": queue}) for queue, age in _snapshot.oldest_queued_age.items()
    ]


def _observe_outbox(_: CallbackOptions) -> list[Observation]:
    return [Observation(_snapshot.outbox_unpublished)]


_meter = metrics.get_meter("auditmind_api")
_meter.create_observable_gauge(
    "auditmind.jobs_backlog",
    callbacks=[_observe_jobs],
    unit="1",
    description="Jobs per queue and state (queued, running, dead).",
)
_meter.create_observable_gauge(
    "auditmind.jobs_oldest_queued_age_seconds",
    callbacks=[_observe_oldest],
    unit="s",
    description="Age of the oldest job still waiting to run, per queue.",
)
_meter.create_observable_gauge(
    "auditmind.outbox_unpublished",
    callbacks=[_observe_outbox],
    unit="1",
    description="Outbox events not yet published.",
)


async def read_backlog(session: AsyncSession) -> BacklogSnapshot:
    jobs = (
        await session.execute(
            text(
                "SELECT queue, state, count(*) AS n FROM platform.jobs "
                "WHERE state IN ('queued', 'running', 'dead') GROUP BY queue, state"
            )
        )
    ).all()
    ages = (
        await session.execute(
            text(
                "SELECT queue, EXTRACT(EPOCH FROM (now() - min(run_at))) AS age "
                "FROM platform.jobs WHERE state = 'queued' AND run_at <= now() GROUP BY queue"
            )
        )
    ).all()
    pending = (
        await session.execute(
            text("SELECT count(*) FROM platform.outbox WHERE published_at IS NULL")
        )
    ).scalar_one()
    return BacklogSnapshot(
        jobs={(r.queue, r.state): int(r.n) for r in jobs},
        oldest_queued_age={r.queue: max(0.0, float(r.age)) for r in ages},
        outbox_unpublished=int(pending),
    )


async def run_backlog_reporter(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    interval_seconds: float = 10.0,
    stop: asyncio.Event | None = None,
) -> None:
    global _snapshot
    stop = stop or asyncio.Event()
    while not stop.is_set():
        try:
            async with session_factory() as session:
                _snapshot = await read_backlog(session)
        except Exception:
            logger.warning("backlog_read_failed", exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            pass
