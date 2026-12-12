"""Request bodies for the Audit Trail context's routes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SetRetentionRequest(BaseModel):
    """Sets the engagement's audit-trail retention period, in years
    (1–10; the default when no setting exists is 7)."""

    retain_years: int = Field(ge=1, le=10)


#: The terminal agent-run outcomes the agent orchestrator may report.
#: ``awaiting_human_review`` / ``running`` are deliberately absent — a run
#: that has not finished has nothing to record in the trail yet, and the
#: endpoint rejects them rather than recording a misleading "completed".
#: ``killed`` is terminal: a force-killed run ended, with its partial step
#: trace preserved, and the trail records it as ``agent.run_killed``.
AGENT_RUN_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"completed", "cannot_conclude", "halted", "failed", "killed"}
)


class AgentRunCompletedRequest(BaseModel):
    """One agent run's terminal outcome, reported by the agent orchestrator
    (the only writer of this endpoint — see the route's docstring).

    The orchestrator forwards the run initiator's bearer token, so the
    caller is a real engagement member; the endpoint still only accepts
    this one fixed action, never an arbitrary audit event."""

    run_id: str = Field(min_length=1)
    use_case: str = Field(min_length=1)
    status: str = Field(min_length=1)
