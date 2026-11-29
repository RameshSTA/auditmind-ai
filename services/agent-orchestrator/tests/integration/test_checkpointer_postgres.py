"""Integration test: a LangGraph run paused at a HITL interrupt survives a restart.

The unit tests prove the wiring (DSN shape, fallback choice); this test proves the
*durability* the wiring exists for, against a real ``AsyncPostgresSaver`` on a real
Postgres: a tiny graph pauses at an interrupt with saver instance A (the process
before the restart), a brand-new saver instance B — same DSN, no shared memory —
resumes it, and the run completes from exactly where it paused.

Prerequisites (same as the other integration tests in this directory):
  * ``AGENT_MIGRATION_DATABASE_URL`` set (a live Postgres), and the agent migrations
    applied (``make agent-migrate``) — that creates the ``agent_checkpoints`` schema
    the DSN's ``search_path`` points at.
  * ``AGENT_TEST_CHECKPOINTER_DSN`` set to a ``psycopg`` DSN for the same database,
    e.g. ``postgresql://auditmind_app:<password>@localhost:5433/auditmind?options=-c%20search_path%3Dagent_checkpoints``.

Skipped automatically without both — CI runs it where a database exists.
"""

from __future__ import annotations

import os
import uuid

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

# The checkpointer import itself needs psycopg + libpq; a venv without them skips
# rather than erroring (CI installs psycopg[binary], so it runs there).
pytest.importorskip(
    "langgraph.checkpoint.postgres.aio",
    reason="Requires psycopg with libpq (psycopg[binary]) to import.",
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("AGENT_TEST_CHECKPOINTER_DSN")
    or not os.environ.get("AGENT_MIGRATION_DATABASE_URL"),
    reason=(
        "Requires a real Postgres instance — set AGENT_TEST_CHECKPOINTER_DSN and "
        "AGENT_MIGRATION_DATABASE_URL to run."
    ),
)


class _State(TypedDict):
    value: str
    approved: bool


def _build_graph(checkpointer):  # type: ignore[no-untyped-def]
    """A minimal HITL graph: start -> review (interrupt) -> finish."""

    async def start(state: _State) -> dict[str, str]:
        return {"value": "started"}

    async def review(state: _State) -> dict[str, object]:
        decision = interrupt("approve?")
        return {"approved": decision == "yes", "value": "reviewed"}

    async def finish(state: _State) -> dict[str, str]:
        return {"value": "done"}

    graph = StateGraph(_State)
    graph.add_node("start", start)
    graph.add_node("review", review)
    graph.add_node("finish", finish)
    graph.add_edge(START, "start")
    graph.add_edge("start", "review")
    graph.add_edge("review", "finish")
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=checkpointer, interrupt_before=["review"])


async def test_hitl_run_survives_a_checkpointer_restart() -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    dsn = os.environ["AGENT_TEST_CHECKPOINTER_DSN"]
    thread_id = f"restart-proof-{uuid.uuid4()}"
    config = {"configurable": {"thread_id": thread_id}}

    # Process 1: run until the HITL interrupt pauses it.
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver_before:
        await saver_before.setup()
        graph_before = _build_graph(saver_before)
        await graph_before.ainvoke({"value": "start", "approved": False}, config)
        snapshot = await graph_before.aget_state(config)
        assert snapshot.next == ("review",)
        assert snapshot.values["value"] == "started"
        assert snapshot.values["approved"] is False

    # Process 2 (simulated by a brand-new saver + graph over the same DSN, sharing no
    # memory with the first): resume the paused run with the reviewer's decision.
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver_after:
        graph_after = _build_graph(saver_after)
        result = await graph_after.ainvoke(Command(resume="yes"), config)

    assert result["value"] == "done"
    assert result["approved"] is True
