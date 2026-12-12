"""Process-wide registry of graph executions currently mid-flight.

Why this module exists: :class:`OrchestrationService` is built fresh per
request (``interface/dependencies.py``'s ``get_orchestration_service``), so an
in-flight registry held on the service instance would be invisible to the
request that later engages the kill-switch — exactly the request that needs
it. The registry therefore lives at module level, like the process-wide
checkpointer in ``infrastructure/checkpointer.py``: one dict for the whole
process, keyed by run id, holding the driving task and a kill event.

What a force-kill does here is deliberately small: ``request_kill`` sets the
run's kill event and cancels its driving task. The driving coroutine itself
(``OrchestrationService._drive_graph``) is what persists the killed state —
it sees the cancellation, or the set event between node executions, and
records ``killed`` through the conditional status transition, so exactly one
writer wins the race against the run finishing normally. This module never
touches the database and never decides a run's status; it is only the
cross-request signalling path.

A run paused at the human-in-the-loop interrupt has no live task and so no
registry entry — killing it is a pure database transition, which
``OrchestrationService.request_kill`` performs without this module.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass
class _InFlightRun:
    """One driving coroutine: its task (cancellable) and its kill event."""

    task: asyncio.Task[object]
    kill_event: asyncio.Event = field(default_factory=asyncio.Event)


# run_id -> the coroutine currently driving that run's graph, if any.
_IN_FLIGHT: dict[str, _InFlightRun] = {}


def register_run(run_id: str) -> asyncio.Event:
    """Records the current task as the driver of ``run_id`` and returns the
    run's kill event (unset). A second registration for the same run replaces
    the first — a run is driven by one task at a time."""
    entry = _InFlightRun(task=asyncio.current_task())  # type: ignore[arg-type]
    _IN_FLIGHT[run_id] = entry
    return entry.kill_event


def unregister_run(run_id: str) -> None:
    """Drops ``run_id`` from the registry — the drive finished (or was
    killed) and no task drives it any more. A kill event set after this point
    belongs to nobody, which is why the database transition, not this dict,
    is the arbiter of the run's final status."""
    _IN_FLIGHT.pop(run_id, None)


def kill_event(run_id: str) -> asyncio.Event | None:
    """The kill event for a mid-flight run, or ``None`` when no task is
    driving it right now."""
    entry = _IN_FLIGHT.get(run_id)
    return entry.kill_event if entry is not None else None


def is_kill_requested(run_id: str) -> bool:
    """Whether a kill has been requested for a mid-flight run."""
    event = kill_event(run_id)
    return event.is_set() if event is not None else False


def request_kill(run_id: str) -> bool:
    """Signals a mid-flight run to stop: sets its kill event and cancels its
    driving task. Returns ``True`` when a live task was found and signalled,
    ``False`` when no task is driving the run right now (a paused run, or one
    that already finished — the caller must still persist the killed state
    through the conditional database transition)."""
    entry = _IN_FLIGHT.get(run_id)
    if entry is None:
        return False
    entry.kill_event.set()
    if not entry.task.done():
        entry.task.cancel()
    return True


def in_flight_run_ids() -> list[str]:
    """The run ids currently being driven in this process, in registration order."""
    return list(_IN_FLIGHT)


def clear_registry() -> None:
    """Empties the registry. Test-only: unit tests that drive runs through
    the real orchestrator share this process, so each test clears the
    registry it registered into rather than leaking entries into the next."""
    _IN_FLIGHT.clear()
