"""Live-stack verification: runs the new platform code against the REAL Postgres and Redis.

    docker compose run --rm -T -v "$PWD/scripts:/scripts:ro" --entrypoint python api \
        /scripts/verify_live_stack.py

Runs with the api container's own settings (app role, real grants, real Redis), so it also proves
the migrations and grants are right. Leaves a few finished rows behind (queue names start with
``verify-``): the app role has no DELETE on platform.jobs, by design.
"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid

from redis.asyncio import Redis

from auditmind_api.shared.backlog import read_backlog
from auditmind_api.shared.cache import RedisCache, get_or_set
from auditmind_api.shared.database import get_engine, get_session_factory
from auditmind_api.shared.idempotency import (
    ClaimResult,
    PostgresIdempotencyStore,
    StoredResponse,
)
from auditmind_api.shared.jobs import (
    Job,
    PermanentJobError,
    PostgresJobQueue,
    process_one,
    run_worker,
)
from auditmind_api.shared.leader_lock import leader_lock
from auditmind_api.shared.outbox import (
    InMemoryPublisher,
    OutboxEvent,
    PgNotifyPublisher,
    add_event,
    fetch_events_after,
    listen,
    relay_once,
)
from auditmind_api.shared.rate_limit import RateLimiter, RedisRateLimiter
from auditmind_api.shared.settings import get_settings

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}".rstrip(), flush=True)


async def verify_idempotency() -> None:
    store = PostgresIdempotencyStore(get_session_factory(), ttl_seconds=60)
    scope = f"verify:{uuid.uuid4().hex[:8]}"
    resp = StoredResponse(201, (("content-type", "application/json"),), b'{"id": "abc"}')

    first = await store.claim(scope, "k1", "fp-a")
    check("idem: first claim is CLAIMED", first.result == ClaimResult.CLAIMED)
    again = await store.claim(scope, "k1", "fp-a")
    check("idem: second claim while running is IN_FLIGHT", again.result == ClaimResult.IN_FLIGHT)
    await store.complete(scope, "k1", resp)
    replay = await store.claim(scope, "k1", "fp-a")
    check(
        "idem: finished key replays the exact stored response",
        replay.result == ClaimResult.REPLAY and replay.response == resp,
    )
    mismatch = await store.claim(scope, "k1", "fp-different")
    check("idem: same key, different request is MISMATCH", mismatch.result == ClaimResult.MISMATCH)

    await store.claim(scope, "k2", "fp")
    await store.release(scope, "k2")
    after_release = await store.claim(scope, "k2", "fp")
    check("idem: released key can be claimed again", after_release.result == ClaimResult.CLAIMED)

    results = await asyncio.gather(*[store.claim(scope, "race", "fp") for _ in range(12)])
    claimed = sum(1 for r in results if r.result == ClaimResult.CLAIMED)
    check("idem: 12 concurrent claims -> exactly one CLAIMED", claimed == 1, f"claimed={claimed}")

    purged = await store.purge_expired()
    check("idem: purge_expired runs", purged >= 0, f"purged={purged}")


async def verify_jobs() -> None:
    queue = PostgresJobQueue(get_session_factory())
    name = f"verify-{uuid.uuid4().hex[:8]}"

    first = await queue.enqueue(name, {"n": 0}, dedupe_key="same")
    dup = await queue.enqueue(name, {"n": 0}, dedupe_key="same")
    check("jobs: dedupe_key blocks a duplicate while open", first is not None and dup is None)

    for n in range(1, 31):
        await queue.enqueue(name, {"n": n})
    claimed: list[str] = []

    async def claimer(i: int) -> None:
        while True:
            job = await queue.claim(name, worker_id=f"c{i}", lease_seconds=60)
            if job is None:
                return
            claimed.append(job.id)
            await queue.complete(job.id)

    await asyncio.gather(*[claimer(i) for i in range(8)])
    check(
        "jobs: 8 concurrent workers claim 31 jobs, each exactly once (SKIP LOCKED)",
        len(claimed) == 31 and len(set(claimed)) == 31,
        f"claimed={len(claimed)} unique={len(set(claimed))}",
    )

    # Retry with backoff, then dead after max_attempts.
    await queue.enqueue(name, {"fail": True}, max_attempts=2)
    job = await queue.claim(name, worker_id="w", lease_seconds=60)
    assert job is not None
    will_retry = await queue.fail(job.id, "boom", retry_in_seconds=0)
    job2 = await queue.claim(name, worker_id="w", lease_seconds=60)
    check(
        "jobs: failed job is retried (attempt 2)",
        will_retry and job2 is not None and job2.attempts == 2,
    )
    assert job2 is not None
    final = await queue.fail(job2.id, "boom again", retry_in_seconds=0)
    check("jobs: dead after max_attempts", final is False)
    check(
        "jobs: dead job is not claimable",
        await queue.claim(name, worker_id="w", lease_seconds=60) is None,
    )

    # Lease expiry: a "crashed" worker's job is picked up again.
    await queue.enqueue(name, {"lease": True})
    crashed = await queue.claim(name, worker_id="crashed", lease_seconds=1)
    await asyncio.sleep(2.2)
    rescued = await queue.claim(name, worker_id="rescuer", lease_seconds=60)
    check(
        "jobs: expired lease is reclaimed by another worker",
        crashed is not None
        and rescued is not None
        and rescued.id == crashed.id
        and rescued.attempts == 2,
    )
    assert rescued is not None
    await queue.complete(rescued.id)

    # Permanent error -> dead immediately.
    await queue.enqueue(name, {"bad": True}, max_attempts=5)

    async def permanent(_job: Job) -> None:
        raise PermanentJobError("nope")

    await process_one(queue, name, permanent, worker_id="w")
    check(
        "jobs: PermanentJobError goes dead immediately",
        await queue.claim(name, worker_id="w", lease_seconds=60) is None,
    )

    # End to end through the worker loop.
    seen: list[int] = []
    stop = asyncio.Event()
    for n in range(5):
        await queue.enqueue(name, {"e2e": n})

    async def handler(job: Job) -> None:
        seen.append(job.payload["e2e"])
        if len(seen) == 5:
            stop.set()

    await asyncio.wait_for(
        run_worker(queue, name, handler, poll_interval_seconds=0.1, stop=stop), timeout=30
    )
    check("jobs: run_worker drains the queue end to end", sorted(seen) == [0, 1, 2, 3, 4])


async def verify_leader_lock() -> None:
    engine = get_engine()
    name = f"verify:{uuid.uuid4().hex[:8]}"
    async with leader_lock(engine, name) as a:
        async with leader_lock(engine, name) as b:
            check("lock: second contender is NOT leader", a is True and b is False, f"a={a} b={b}")
    async with leader_lock(engine, name) as c:
        check("lock: lock is free again after release", c is True)


async def verify_redis() -> None:
    url = get_settings().redis_url
    client = Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
    prefix = f"verify:{uuid.uuid4().hex[:8]}:"
    check("redis: PING", await client.ping() is True)

    one = RedisRateLimiter(client, fallback=RateLimiter(), window_seconds=2, key_prefix=prefix)
    two = RedisRateLimiter(client, fallback=RateLimiter(), window_seconds=2, key_prefix=prefix)
    outcomes = []
    for i in range(6):
        limiter = one if i % 2 == 0 else two  # two "replicas" share one budget
        outcomes.append(await limiter.allow("user", limit=5))
    check(
        "redis: two limiters share one 5/window budget",
        outcomes == [True] * 5 + [False],
        str(outcomes),
    )
    wait = await one.retry_after_seconds("user")
    check("redis: retry_after reports a wait", 0 < wait <= 2.0, f"{wait:.2f}s")
    await asyncio.sleep(2.1)
    check("redis: window slides, allowed again", await one.allow("user", limit=5) is True)

    dead = Redis.from_url("redis://127.0.0.1:1/0", socket_timeout=0.25, socket_connect_timeout=0.25)
    broken = RedisRateLimiter(dead, fallback=RateLimiter(), window_seconds=60, key_prefix=prefix)
    started = time.monotonic()
    ok = [await broken.allow("x", limit=2) for _ in range(3)]
    check(
        "redis: outage falls back to in-memory limiter",
        ok == [True, True, False] and time.monotonic() - started < 3,
        str(ok),
    )
    await client.aclose()
    await dead.aclose()


async def verify_outbox() -> None:
    factory = get_session_factory()
    topic = f"verify-{uuid.uuid4().hex[:8]}"
    dsn = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://")
    got: list[tuple[int, str]] = []
    stop = asyncio.Event()

    async def on_event(event_id: int, event_topic: str) -> None:
        got.append((event_id, event_topic))

    listener = asyncio.create_task(listen(dsn, on_event, stop=stop))
    await asyncio.sleep(0.5)  # let LISTEN register

    # A rolled-back change leaves no event.
    async with factory() as session:
        await add_event(session, topic, {"n": "rolled-back"})
        await session.rollback()
    # A committed change leaves exactly one.
    async with factory() as session:
        await add_event(session, topic, {"n": "committed"})
        await session.commit()

    published = await relay_once(factory, PgNotifyPublisher())
    await asyncio.sleep(0.8)
    mine = [g for g in got if g[1] == topic]
    check(
        "outbox: rollback leaves no event, commit leaves one",
        len(mine) == 1,
        f"notified={len(mine)} relayed={published}",
    )
    check("outbox: LISTEN/NOTIFY delivered the event to a subscriber", len(mine) == 1)

    again = await relay_once(factory, PgNotifyPublisher())
    check("outbox: published rows are not published twice", again == 0, f"again={again}")

    async with factory() as session:
        caught_up = await fetch_events_after(session, mine[0][0] - 1, limit=1)
    check(
        "outbox: catch-up read returns the event with its payload",
        len(caught_up) == 1 and caught_up[0].payload == {"n": "committed"},
    )

    # A failing publisher stamps nothing and records the error; the next relay delivers it.
    async with factory() as session:
        await add_event(session, topic, {"n": "retry"})
        await session.commit()

    class Boom:
        async def publish(self, session: object, event: OutboxEvent) -> None:
            raise RuntimeError("broker down")

    failed = await relay_once(factory, Boom())  # type: ignore[arg-type]
    mem = InMemoryPublisher()
    delivered = await relay_once(factory, mem)
    check(
        "outbox: failed publish is retried on the next pass",
        failed == 0 and delivered >= 1 and any(e.topic == topic for e in mem.published),
        f"failed={failed} delivered={delivered}",
    )

    stop.set()
    await listener


async def verify_backlog() -> None:
    async with get_session_factory()() as session:
        snap = await read_backlog(session)
    check(
        "backlog: snapshot reads jobs and outbox from Postgres",
        isinstance(snap.outbox_unpublished, int) and isinstance(snap.jobs, dict),
        f"queues={sorted({q for q, _ in snap.jobs})} outbox_unpublished={snap.outbox_unpublished}",
    )


async def verify_cache() -> None:
    settings = get_settings()
    client = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=0.5)
    cache = RedisCache(client, prefix=f"verify:{uuid.uuid4().hex[:6]}:")
    calls = 0

    async def compute() -> dict[str, int]:
        nonlocal calls
        calls += 1
        return {"n": calls}

    a = await get_or_set(cache, "k", compute, ttl_seconds=1)
    b = await get_or_set(cache, "k", compute, ttl_seconds=1)
    check("cache: second read is served from Redis", a == b == {"n": 1} and calls == 1)
    await asyncio.sleep(1.2)
    c = await get_or_set(cache, "k", compute, ttl_seconds=1)
    check("cache: entry expires after its TTL", c == {"n": 2} and calls == 2)
    await client.aclose()


async def main() -> int:
    settings = get_settings()
    print(
        f"redis_url={settings.redis_url!r} rate_limit_backend={settings.rate_limit_backend} "
        f"idempotency_backend={settings.idempotency_backend}",
        flush=True,
    )
    for step in (
        verify_idempotency,
        verify_jobs,
        verify_leader_lock,
        verify_redis,
        verify_outbox,
        verify_cache,
        verify_backlog,
    ):
        try:
            await step()
        except Exception as exc:  # report and keep going
            check(f"{step.__name__} crashed", False, f"{type(exc).__name__}: {exc}")
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
