"""Transactional outbox with a relay and Postgres LISTEN/NOTIFY as the pub/sub channel.

The problem: "save the change, then announce it" can lose the announcement (crash between the
two) or announce a change that then rolls back. The fix: write the event into ``platform.outbox``
in the *same transaction* as the change (:func:`add_event`). A relay (:func:`relay_once`) later
publishes unpublished rows and marks them published.

Delivery is at least once. If the relay crashes after publishing but before it commits, the event
is published again on the next pass, so subscribers must de-duplicate on the event ``id``.

Publishers:
* :class:`PgNotifyPublisher` sends ``pg_notify`` on the relay's own transaction, so the notify and
  the "published" stamp commit together. NOTIFY payloads are capped at about 8 KB, so it sends
  only ``{"id", "topic"}``; a subscriber reads the row for the full payload if it needs it.
* :class:`InMemoryPublisher` (tests, single process) calls registered handlers directly.

Subscribers: :func:`listen` holds one dedicated asyncpg connection per process and calls a
handler for each notification. A missed notification (subscriber down) is not lost: the row stays
in the outbox and :func:`fetch_events_after` lets a subscriber catch up from its last seen id.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = structlog.get_logger(__name__)

OUTBOX_CHANNEL = "am_outbox"


@dataclass(frozen=True)
class OutboxEvent:
    id: int
    topic: str
    payload: dict[str, Any]


class Publisher(Protocol):
    async def publish(self, session: AsyncSession, event: OutboxEvent) -> None: ...


async def add_event(session: AsyncSession, topic: str, payload: dict[str, Any]) -> None:
    """Records an event on the caller's session. It commits or rolls back with the caller's
    transaction; that is the whole point, so call it before the caller commits."""
    await session.execute(
        text(
            "INSERT INTO platform.outbox (topic, payload) "
            "VALUES (:topic, CAST(:payload AS jsonb))"
        ),
        {"topic": topic, "payload": json.dumps(payload)},
    )


class PgNotifyPublisher:
    async def publish(self, session: AsyncSession, event: OutboxEvent) -> None:
        await session.execute(
            text("SELECT pg_notify(:channel, :body)"),
            {
                "channel": OUTBOX_CHANNEL,
                "body": json.dumps({"id": event.id, "topic": event.topic}),
            },
        )


Handler = Callable[[OutboxEvent], Awaitable[None]]


class InMemoryPublisher:
    def __init__(self) -> None:
        self._handlers: list[Handler] = []
        self.published: list[OutboxEvent] = []

    def subscribe(self, handler: Handler) -> None:
        self._handlers.append(handler)

    async def publish(self, session: AsyncSession, event: OutboxEvent) -> None:
        self.published.append(event)
        for handler in self._handlers:
            await handler(event)


async def relay_once(
    session_factory: async_sessionmaker[AsyncSession],
    publisher: Publisher,
    *,
    batch_size: int = 100,
) -> int:
    """Publishes up to ``batch_size`` unpublished events in id order. Returns how many were
    published. One transaction: if the publisher raises, nothing in the batch is stamped, the
    failure is recorded on the first failing row, and the batch is retried next pass."""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT id, topic, payload FROM platform.outbox "
                    "WHERE published_at IS NULL ORDER BY id "
                    "LIMIT :n FOR UPDATE SKIP LOCKED"
                ),
                {"n": batch_size},
            )
        ).all()
        published = 0
        try:
            for row in rows:
                await publisher.publish(
                    session, OutboxEvent(id=row.id, topic=row.topic, payload=row.payload)
                )
                await session.execute(
                    text("UPDATE platform.outbox SET published_at = now() WHERE id = :id"),
                    {"id": row.id},
                )
                published += 1
            await session.commit()
        except Exception as exc:
            await session.rollback()
            failed_id = rows[published].id if published < len(rows) else None
            logger.error("outbox_publish_failed", event_id=failed_id, exc_info=True)
            if failed_id is not None:
                async with session_factory.begin() as err_session:
                    await err_session.execute(
                        text(
                            "UPDATE platform.outbox SET attempts = attempts + 1, "
                            "last_error = :err WHERE id = :id"
                        ),
                        {"err": f"{type(exc).__name__}: {exc}"[:500], "id": failed_id},
                    )
            return 0
        return published


async def fetch_events_after(
    session: AsyncSession, after_id: int, *, limit: int = 100
) -> list[OutboxEvent]:
    """Catch-up read for a subscriber that was down: events with ``id > after_id``, in order."""
    rows = (
        await session.execute(
            text(
                "SELECT id, topic, payload FROM platform.outbox "
                "WHERE id > :after AND published_at IS NOT NULL ORDER BY id LIMIT :n"
            ),
            {"after": after_id, "n": limit},
        )
    ).all()
    return [OutboxEvent(id=r.id, topic=r.topic, payload=r.payload) for r in rows]


async def run_relay(
    session_factory: async_sessionmaker[AsyncSession],
    publisher: Publisher,
    *,
    poll_interval_seconds: float = 1.0,
    stop: asyncio.Event | None = None,
) -> None:
    """Loops :func:`relay_once` until ``stop`` is set; drains back to back when busy."""
    stop = stop or asyncio.Event()
    logger.info("outbox_relay_started")
    while not stop.is_set():
        try:
            worked = await relay_once(session_factory, publisher) > 0
        except Exception:
            logger.error("outbox_relay_loop_error", exc_info=True)
            worked = False
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_interval_seconds)
            except TimeoutError:
                pass
    logger.info("outbox_relay_stopped")


async def listen(
    dsn: str,
    handler: Callable[[int, str], Awaitable[None]],
    *,
    stop: asyncio.Event,
) -> None:
    """Calls ``handler(event_id, topic)`` for every NOTIFY on the outbox channel until ``stop``.

    ``dsn`` is a plain ``postgresql://`` URL (not the SQLAlchemy ``+asyncpg`` form).
    """
    import asyncpg

    conn = await asyncpg.connect(dsn)
    queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()

    def _on_notify(_conn: Any, _pid: int, _channel: str, payload: str) -> None:
        try:
            data = json.loads(payload)
            queue.put_nowait((int(data["id"]), str(data["topic"])))
        except (ValueError, KeyError, TypeError):
            logger.warning("outbox_bad_notify_payload")

    await conn.add_listener(OUTBOX_CHANNEL, _on_notify)
    try:
        while not stop.is_set():
            try:
                event_id, topic = await asyncio.wait_for(queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            try:
                await handler(event_id, topic)
            except Exception:
                logger.error("outbox_handler_failed", event_id=event_id, exc_info=True)
    finally:
        await conn.remove_listener(OUTBOX_CHANNEL, _on_notify)
        await conn.close()
