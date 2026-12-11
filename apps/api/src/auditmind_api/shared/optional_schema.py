"""Reads against another deployable's tables (e.g. the agent service's ``agent.*`` schema) that
may legitimately be absent.

The API and the agent orchestrator are separate deployables sharing one Postgres. When the API runs
without the agent service's migrations applied, a plain ``SELECT … FROM agent.eval_runs`` fails
with ``undefined_table`` — and because Postgres then aborts the *whole* transaction, an optional
read took down the caller's unrelated work (report generation returned HTTP 500). Running the read
inside a SAVEPOINT confines the failure to the read; a missing schema is reported as "no data".

Only ``undefined_table``/``invalid_schema_name`` are tolerated — any other database error (a typo,
a permission problem, a constraint) still propagates, so real bugs are not masked.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")

# SQLSTATE 42P01 undefined_table, 3F000 invalid_schema_name.
_MISSING_RELATION_SQLSTATES = frozenset({"42P01", "3F000"})


def _sqlstate(exc: DBAPIError) -> str | None:
    for candidate in (exc.orig, getattr(exc.orig, "__cause__", None)):
        state = getattr(candidate, "sqlstate", None)
        if isinstance(state, str):
            return state
    return None


async def read_if_schema_present(
    session: AsyncSession, read: Callable[[], Awaitable[T]], *, default: T
) -> T:
    """Runs ``read`` in a SAVEPOINT; returns ``default`` if the relation it needs does not exist."""
    try:
        async with session.begin_nested():
            return await read()
    except DBAPIError as exc:
        if _sqlstate(exc) in _MISSING_RELATION_SQLSTATES:
            return default
        raise
