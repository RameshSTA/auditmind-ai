"""Unit tests for shared/jobs.py: the queue semantics (on the in-memory queue, which mirrors the
Postgres one), the worker functions, and the syntax of every Postgres statement. Real
``FOR UPDATE SKIP LOCKED`` behaviour needs a database and is covered by the integration suite."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from auditmind_api.shared.jobs import (
    InMemoryJobQueue,
    Job,
    PermanentJobError,
    PostgresJobQueue,
    process_one,
    run_worker,
)

Q = "ingestion"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _queue() -> tuple[InMemoryJobQueue, Clock]:
    clock = Clock()
    return InMemoryJobQueue(clock=clock), clock


# --------------------------------------------------------------------------------- queue


async def test_claims_the_oldest_ready_job_first() -> None:
    queue, clock = _queue()
    first = await queue.enqueue(Q, {"n": 1})
    clock.advance(1)
    await queue.enqueue(Q, {"n": 2})
    job = await queue.claim(Q, worker_id="w1", lease_seconds=60)
    assert job is not None and job.id == first and job.payload == {"n": 1}
    assert job.attempts == 1


async def test_empty_queue_and_other_queues_return_nothing() -> None:
    queue, _ = _queue()
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is None
    await queue.enqueue("reports", {})
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is None


async def test_a_job_scheduled_for_later_is_not_claimable_yet() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {}, run_at=clock() + timedelta(seconds=30))
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is None
    clock.advance(31)
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is not None


async def test_a_running_job_cannot_be_claimed_twice() -> None:
    queue, _ = _queue()
    await queue.enqueue(Q, {})
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is not None
    assert await queue.claim(Q, worker_id="w2", lease_seconds=60) is None


async def test_dedupe_key_blocks_duplicates_until_the_first_finishes() -> None:
    queue, _ = _queue()
    first = await queue.enqueue(Q, {}, dedupe_key="doc-1")
    assert first is not None
    assert await queue.enqueue(Q, {}, dedupe_key="doc-1") is None  # queued
    job = await queue.claim(Q, worker_id="w1", lease_seconds=60)
    assert job is not None
    assert await queue.enqueue(Q, {}, dedupe_key="doc-1") is None  # running
    await queue.complete(job.id)
    assert await queue.enqueue(Q, {}, dedupe_key="doc-1") is not None  # done: allowed again
    assert await queue.enqueue("other-queue", {}, dedupe_key="doc-1") is not None


async def test_failed_job_is_retried_after_the_delay_with_a_higher_attempt_count() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {})
    job = await queue.claim(Q, worker_id="w1", lease_seconds=60)
    assert job is not None
    assert await queue.fail(job.id, "boom", retry_in_seconds=10) is True
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is None
    clock.advance(11)
    retry = await queue.claim(Q, worker_id="w1", lease_seconds=60)
    assert retry is not None and retry.id == job.id and retry.attempts == 2


async def test_job_goes_dead_after_max_attempts() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {}, max_attempts=2)
    for attempt in (1, 2):
        job = await queue.claim(Q, worker_id="w1", lease_seconds=60)
        assert job is not None and job.attempts == attempt
        will_retry = await queue.fail(job.id, "boom", retry_in_seconds=0)
        assert will_retry is (attempt == 1)
        clock.advance(1)
    assert await queue.claim(Q, worker_id="w1", lease_seconds=60) is None
    assert next(iter(queue.rows.values())).state == "dead"


async def test_permanent_failure_is_dead_immediately() -> None:
    queue, _ = _queue()
    await queue.enqueue(Q, {}, max_attempts=5)
    job = await queue.claim(Q, worker_id="w1", lease_seconds=60)
    assert job is not None
    assert await queue.fail(job.id, "bad payload", retry_in_seconds=0, permanent=True) is False
    assert next(iter(queue.rows.values())).state == "dead"


async def test_crashed_workers_job_is_reclaimed_after_the_lease_expires() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {"n": 1})
    first = await queue.claim(Q, worker_id="w1", lease_seconds=10)  # w1 then "crashes"
    assert first is not None
    clock.advance(5)
    assert await queue.claim(Q, worker_id="w2", lease_seconds=10) is None  # lease still valid
    clock.advance(6)
    again = await queue.claim(Q, worker_id="w2", lease_seconds=10)
    assert again is not None and again.id == first.id and again.attempts == 2


async def test_expired_lease_on_the_last_attempt_is_dead_not_reclaimed() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {}, max_attempts=1)
    assert await queue.claim(Q, worker_id="w1", lease_seconds=10) is not None
    clock.advance(11)
    assert await queue.claim(Q, worker_id="w2", lease_seconds=10) is None
    assert next(iter(queue.rows.values())).state == "dead"


async def test_concurrent_claims_never_hand_out_the_same_job_twice() -> None:
    queue, _ = _queue()
    for n in range(5):
        await queue.enqueue(Q, {"n": n})
    claims = await asyncio.gather(
        *[queue.claim(Q, worker_id=f"w{i}", lease_seconds=60) for i in range(12)]
    )
    ids = [job.id for job in claims if job is not None]
    assert len(ids) == 5 and len(set(ids)) == 5


# --------------------------------------------------------------------------------- worker


async def test_process_one_runs_the_handler_and_completes_the_job() -> None:
    queue, _ = _queue()
    await queue.enqueue(Q, {"doc": "a"})
    seen: list[Job] = []

    async def handler(job: Job) -> None:
        seen.append(job)

    assert await process_one(queue, Q, handler, worker_id="w1") is True
    assert seen[0].payload == {"doc": "a"}
    assert next(iter(queue.rows.values())).state == "done"
    assert await process_one(queue, Q, handler, worker_id="w1") is False  # nothing left


async def test_process_one_retries_a_failing_handler_with_backoff() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {})

    async def handler(job: Job) -> None:
        raise RuntimeError("upstream down")

    assert await process_one(queue, Q, handler, worker_id="w1") is True
    row = next(iter(queue.rows.values()))
    assert row.state == "queued" and row.last_error == "RuntimeError: upstream down"
    assert row.run_at > clock()  # pushed into the future by the backoff delay


async def test_process_one_sends_permanent_errors_straight_to_dead() -> None:
    queue, _ = _queue()
    await queue.enqueue(Q, {}, max_attempts=5)

    async def handler(job: Job) -> None:
        raise PermanentJobError("document no longer exists")

    await process_one(queue, Q, handler, worker_id="w1")
    row = next(iter(queue.rows.values()))
    assert row.state == "dead" and row.attempts == 1


async def test_backoff_grows_with_each_attempt() -> None:
    queue, clock = _queue()
    await queue.enqueue(Q, {}, max_attempts=10)

    async def handler(job: Job) -> None:
        raise RuntimeError("x")

    delays: list[float] = []
    for _ in range(4):
        await process_one(queue, Q, handler, worker_id="w1")
        row = next(iter(queue.rows.values()))
        delays.append((row.run_at - clock()).total_seconds())
        clock.advance(delays[-1] + 1)
    assert delays == sorted(delays) and delays[-1] > delays[0]


async def test_run_worker_drains_the_queue_and_stops_on_request() -> None:
    queue = InMemoryJobQueue()
    for n in range(3):
        await queue.enqueue(Q, {"n": n})
    done: list[int] = []
    stop = asyncio.Event()

    async def handler(job: Job) -> None:
        done.append(job.payload["n"])
        if len(done) == 3:
            stop.set()

    await asyncio.wait_for(
        run_worker(queue, Q, handler, poll_interval_seconds=0.01, stop=stop), timeout=5
    )
    assert sorted(done) == [0, 1, 2]


async def test_run_worker_survives_a_failing_queue() -> None:
    class FlakyQueue(InMemoryJobQueue):
        calls = 0

        async def claim(self, queue: str, *, worker_id: str, lease_seconds: float) -> Job | None:
            FlakyQueue.calls += 1
            if FlakyQueue.calls == 1:
                raise ConnectionError("database restarting")
            return await super().claim(queue, worker_id=worker_id, lease_seconds=lease_seconds)

    queue = FlakyQueue()
    await queue.enqueue(Q, {})
    stop = asyncio.Event()

    async def handler(job: Job) -> None:
        stop.set()

    await asyncio.wait_for(
        run_worker(queue, Q, handler, poll_interval_seconds=0.01, stop=stop), timeout=5
    )
    assert next(iter(queue.rows.values())).state == "done"


# ------------------------------------------------------------------------ postgres syntax


async def test_every_postgres_statement_is_valid_postgres_sql() -> None:
    pglast = pytest.importorskip("pglast")
    import auditmind_api.shared.jobs as jobs_module

    captured: list[str] = []
    real_text = jobs_module.text

    def spy(sql: str) -> Any:
        captured.append(sql)
        return real_text(sql)

    class Result:
        def first(self) -> None:
            return None

    class Session:
        async def execute(self, *_args: Any, **_kwargs: Any) -> Result:
            return Result()

    class Begin:
        async def __aenter__(self) -> Session:
            return Session()

        async def __aexit__(self, *_exc: object) -> None:
            return None

    class Factory:
        def begin(self) -> Begin:
            return Begin()

    jobs_module.text = spy  # type: ignore[assignment]
    try:
        pg_queue = PostgresJobQueue(Factory())  # type: ignore[arg-type]
        await pg_queue.enqueue(Q, {"a": 1}, dedupe_key="k")
        await pg_queue.claim(Q, worker_id="w", lease_seconds=5)
        await pg_queue.complete("00000000-0000-0000-0000-000000000000")
        await pg_queue.fail("00000000-0000-0000-0000-000000000000", "e", retry_in_seconds=1)
    finally:
        jobs_module.text = real_text  # type: ignore[assignment]

    assert len(captured) == 5  # enqueue, dead-sweep, claim, complete, fail
    for sql in captured:
        names = sorted(set(re.findall(r"(?<!:):(\w+)", sql)))
        index = {name: i + 1 for i, name in enumerate(names)}
        converted = re.sub(r"(?<!:):(\w+)", lambda m, ix=index: f"${ix[m.group(1)]}", sql)
        pglast.parse_sql(converted)  # raises on a syntax error
