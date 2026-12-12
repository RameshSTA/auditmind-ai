"""Leader election with a Postgres advisory lock.

Some work must run on exactly one instance at a time: the scheduler pass, the retention job. With
more than one replica (or an operator who starts the script twice) every instance would run it.
Postgres already gives us a lock service: a *session-level advisory lock* is held by one database
connection, is released the moment that connection ends (so a crashed leader never blocks the
others), and needs no extra infrastructure.

Usage::

    async with leader_lock(get_engine(), "auditmind:scheduler") as is_leader:
        if not is_leader:
            return          # someone else is running this pass
        await run_pass()

The lock is held on one dedicated connection for the whole ``with`` block, separate from any
session the work itself uses. ``pg_try_advisory_lock`` never waits: a non-leader gets ``False``
immediately and decides what to do (skip this pass, try again next interval).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = structlog.get_logger(__name__)

# hashtextextended maps the lock name to the bigint key advisory locks need, so callers use
# readable names and two different names cannot collide on a hand-picked number.
_TRY_LOCK = text("SELECT pg_try_advisory_lock(hashtextextended(:name, 0))")
_UNLOCK = text("SELECT pg_advisory_unlock(hashtextextended(:name, 0))")


@asynccontextmanager
async def leader_lock(engine: AsyncEngine, name: str) -> AsyncIterator[bool]:
    """Yields ``True`` if this process now holds the lock called ``name``, ``False`` if another
    connection holds it. The lock is released on exit, including when the body raises."""
    async with engine.connect() as conn:
        acquired = bool((await conn.execute(_TRY_LOCK, {"name": name})).scalar())
        logger.info("leader_lock", name=name, acquired=acquired)
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await conn.execute(_UNLOCK, {"name": name})
                except Exception:
                    # Closing the connection below drops the session lock anyway; make sure the
                    # broken connection is not handed back to the pool still holding it.
                    logger.warning("leader_unlock_failed", name=name, exc_info=True)
                    await conn.invalidate()
