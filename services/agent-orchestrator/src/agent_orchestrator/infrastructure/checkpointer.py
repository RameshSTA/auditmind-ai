"""Durable LangGraph checkpointer for the investigation agent — the fix for HITL runs
being lost on restart.

The problem this replaces: ``interface/dependencies.py`` held a process-wide
``InMemorySaver``. A run paused at the human-in-the-loop interrupt survived across
requests *within one process*, but a restart (deploy, crash, container recreate) wiped
every checkpoint — ``resume_after_review`` then resumed into an empty state instead of
the paused run. A reviewer approving a real investigation after a restart got a failure
instead of a report.

The fix: :class:`AsyncPostgresSaver` from ``langgraph-checkpoint-postgres`` (already a
declared dependency), writing its own tables into a dedicated ``agent_checkpoints``
schema — *not* the ``agent`` schema, and *not* the old ``agent.checkpoints`` table:

* ``agent.checkpoints`` (migration ``e1f2a3b4c5d6``) was a hand-modelled table the
  LangGraph checkpointer never wrote to — its columns (``run_id``, ``step_name``,
  ``state`` JSONB) do not match the checkpointer's own tables (``thread_id``,
  ``checkpoint_ns``, ``checkpoint_id``, ``checkpoint`` JSONB, plus ``checkpoint_blobs``
  and ``checkpoint_writes``). It was dead schema from day one; the migration that
  ships with this module drops it.
* The checkpointer's tables are unqualified names (``checkpoints``,
  ``checkpoint_blobs``, ``checkpoint_writes``, ``checkpoint_migrations``), so they land
  in whatever schema the connection's ``search_path`` names. Pointing that at a
  dedicated ``agent_checkpoints`` schema keeps them out of ``agent`` (no collision
  with the dropped table, no confusion with application tables) and out of
  ``public``.

Tenancy, stated plainly: these tables carry **no RLS policy** — the checkpointer
writes them directly through its own connection, outside SQLAlchemy and outside the
``app.current_user_id`` session variable, so no policy could apply. Isolation rests
on two other facts: a checkpoint is only reachable by its ``thread_id``, which is the
run's UUID (unguessable, never listed), and every route that starts or resumes a run
re-checks engagement membership (``require_engagement_member``) before the graph is
ever invoked. That is weaker than RLS and is documented as such, not hidden.

Fallback: if Postgres is unreachable at startup — or ``psycopg`` cannot even be
imported (no system ``libpq``; the ``psycopg[binary]`` dependency bundles it, but a
bare venv may still lack it) — startup logs a warning and falls back to the old
``InMemorySaver`` rather than refusing to boot. The service stays usable; HITL
durability is what is lost, and the log line says so. This is a deliberate
availability-over-durability choice for local dev, not a silent downgrade: the
fallback is loud, and ``get_checkpointer_backend()`` reports which backend is live.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from urllib.parse import quote

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from agent_orchestrator.shared.logging import get_logger
from agent_orchestrator.shared.settings import Settings

logger = get_logger(__name__)

# The dedicated schema the checkpointer's tables live in. Created by this service's
# Alembic migration (``d3a70004de04``), which also grants the least-privilege app role
# USAGE + CREATE on it — the app role must be able to *create* the tables, because
# ``AsyncPostgresSaver.setup()`` issues the CREATE TABLEs itself on first use.
CHECKPOINT_SCHEMA = "agent_checkpoints"

_saver: BaseCheckpointSaver[Any] | None = None
_backend: str = "memory"
_exit_stack: AsyncExitStack | None = None
# Pre-init fallback: one shared in-memory saver, so two callers before startup get the
# same object (a fresh saver per call would silently lose checkpoints between requests,
# the exact bug the first version of this dependency had).
_fallback = InMemorySaver()


def build_checkpointer_dsn(settings: Settings, *, schema: str = CHECKPOINT_SCHEMA) -> str:
    """A ``psycopg`` (not SQLAlchemy/asyncpg) connection string for the checkpointer.

    ``AsyncPostgresSaver`` connects with ``psycopg``'s own ``AsyncConnection``, so this
    DSN is ``postgresql://`` — deliberately *not* ``settings.database_url``, which is a
    ``postgresql+asyncpg://`` SQLAlchemy URL the checkpointer cannot use. The password
    is percent-encoded (a password containing ``@``, ``:`` or ``/`` would otherwise
    corrupt the DSN), and ``options`` pins the connection's ``search_path`` to the
    checkpoint schema so the checkpointer's unqualified table names land there.
    """
    password = quote(settings.database_app_password, safe="")
    options = quote(f"-c search_path={schema}", safe="")
    return (
        f"postgresql://{settings.database_app_user}:{password}"
        f"@{settings.database_host}:{settings.database_port}/{settings.database_name}"
        f"?options={options}"
    )


@asynccontextmanager
async def _open_postgres_saver(dsn: str) -> AsyncIterator[Any]:
    """Opens one :class:`AsyncPostgresSaver` from a DSN. Kept as its own context manager
    (rather than inlining the import in :func:`init_checkpointer`) so tests can replace
    exactly this seam with a fake saver — the ``psycopg`` import itself is lazy, so
    importing this module never fails on a machine without ``libpq`` installed."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        yield saver


async def init_checkpointer(
    settings: Settings, *, schema: str = CHECKPOINT_SCHEMA
) -> BaseCheckpointSaver[Any]:
    """Initialises the process-wide checkpointer: Postgres when reachable, in-memory
    fallback otherwise. Idempotent — a second call returns the already-initialised
    saver. Called once from the app lifespan; :func:`get_checkpointer` serves requests.
    """
    global _saver, _backend, _exit_stack
    if _saver is not None:
        return _saver
    dsn = build_checkpointer_dsn(settings, schema=schema)
    try:
        stack = AsyncExitStack()
        saver = await stack.enter_async_context(_open_postgres_saver(dsn))
        await saver.setup()
    except Exception as exc:
        # Deliberate availability-over-durability fallback (see module docstring): the
        # service boots and serves, HITL runs just don't survive a restart — and the
        # warning names the cause so nobody mistakes the fallback for the real thing.
        logger.warning(
            "checkpointer_postgres_unavailable_falling_back_to_memory",
            schema=schema,
            error=str(exc),
        )
        _saver = _fallback
        _backend = "memory"
        return _saver
    _exit_stack = stack
    _saver = saver
    _backend = "postgres"
    logger.info("checkpointer_postgres_ready", schema=schema)
    return _saver


def get_checkpointer() -> BaseCheckpointSaver[Any]:
    """The process-wide checkpointer — the Postgres saver after a successful startup,
    the shared in-memory fallback before startup or when Postgres was unreachable.
    This is what ``interface/dependencies.py`` hands to every ``OrchestrationService``,
    so a run started in one request resumes from a later one (and, on the Postgres
    backend, from a later process)."""
    return _saver if _saver is not None else _fallback


def get_checkpointer_backend() -> str:
    """``"postgres"`` when checkpoints are durable, ``"memory"`` when the fallback is
    live — what the startup log and (via the lifespan) the operator sees."""
    return _backend


async def close_checkpointer() -> None:
    """Shuts down the process-wide checkpointer (lifespan shutdown): closes the
    Postgres connection held by the saver and resets to the pre-init fallback, so a
    test that initialised and closed can re-initialise cleanly afterwards."""
    global _saver, _backend, _exit_stack
    if _exit_stack is not None:
        await _exit_stack.aclose()
    _exit_stack = None
    _saver = None
    _backend = "memory"
