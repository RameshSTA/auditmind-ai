"""Unit tests for Wave 5 specialist subagents — routing through the
Wave 1 aliases, the gated adjudicator, verdict parsing, and the
recorded activity + trace.

All against the shared ``FakeLlmClient`` and in-memory fake
repositories: no database, no HTTP, no real model.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.application.subagents import (
    SubagentService,
    parse_subagent_response,
)
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.reasoning import (
    ReasoningTrace,
    SubagentActivity,
    SubagentRole,
    SubagentVerdict,
)
from agent_orchestrator.shared.errors import ValidationError
from tests.conftest import FakeLlmClient

ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
RUN = "22222222-2222-2222-2222-222222222222"


class FakeActivityRepository:
    def __init__(self) -> None:
        self.activities: list[SubagentActivity] = []

    async def record(self, activity: SubagentActivity) -> SubagentActivity:
        stored = SubagentActivity(
            id=f"act-{len(self.activities) + 1}",
            engagement_id=activity.engagement_id,
            role=activity.role,
            model_alias=activity.model_alias,
            task=activity.task,
            summary=activity.summary,
            verdict=activity.verdict,
            run_id=activity.run_id,
            finding_id=activity.finding_id,
            confidence=activity.confidence,
            challenge_notes=activity.challenge_notes,
        )
        self.activities.append(stored)
        return stored

    async def list_for_run(self, run_id: str) -> list[SubagentActivity]:
        return [a for a in self.activities if a.run_id == run_id]

    async def list_for_engagement(self, engagement_id: str) -> list[SubagentActivity]:
        return [a for a in self.activities if a.engagement_id == engagement_id]


class FakeTraceRepository:
    def __init__(self) -> None:
        self.traces: list[ReasoningTrace] = []

    async def record(self, trace: ReasoningTrace) -> ReasoningTrace:
        self.traces.append(trace)
        return trace

    async def get_by_id(self, trace_id: str) -> ReasoningTrace | None:
        return None

    async def list_for_finding(self, finding_id: str) -> list[ReasoningTrace]:
        return [t for t in self.traces if t.finding_id == finding_id]

    async def list_for_run(self, run_id: str) -> list[ReasoningTrace]:
        return [t for t in self.traces if t.run_id == run_id]

    async def total_thinking_tokens_for_run(self, run_id: str) -> int:
        return 0


def _evidence() -> list[RetrievedChunk]:
    return [
        RetrievedChunk(
            chunk_id="c1",
            document_id="d1",
            text="Invoice INV-10456 for $2,321.70 from Meridian Supplies.",
            rank=0.01,
        )
    ]


def test_parse_agree_response() -> None:
    verdict, confidence, summary = parse_subagent_response(
        "VERDICT: AGREE\nCONFIDENCE: 0.85\nThe invoice matches the ledger."
    )
    assert verdict == SubagentVerdict.AGREE
    assert confidence == 0.85
    assert summary == "The invoice matches the ledger."


def test_parse_challenge_response() -> None:
    verdict, confidence, summary = parse_subagent_response(
        "VERDICT: CHALLENGE\nCONFIDENCE: 0.4\nThe cited chunk does not support the amount."
    )
    assert verdict == SubagentVerdict.CHALLENGE
    assert confidence == 0.4
    assert "does not support" in summary


def test_unparseable_response_abstains_never_agrees() -> None:
    verdict, confidence, summary = parse_subagent_response("Looks fine to me, probably.")
    assert verdict == SubagentVerdict.ABSTAIN
    assert confidence is None
    assert summary == "Looks fine to me, probably."


async def test_explorer_routes_to_cheap_alias() -> None:
    client = FakeLlmClient(
        responses=["VERDICT: AGREE\nCONFIDENCE: 0.9\nExplored: one invoice found."]
    )
    service = SubagentService(llm_client=client)
    activity = await service.run_subagent(
        engagement_id=ENGAGEMENT,
        role=SubagentRole.EXPLORER,
        task="Explore duplicate payments.",
        evidence=_evidence(),
        run_id=RUN,
    )
    assert activity.model_alias == "audit-cheap"
    assert client.calls[0][0] == "audit-cheap"
    assert activity.verdict == SubagentVerdict.AGREE
    assert activity.role == SubagentRole.EXPLORER


async def test_reviewer_routes_to_primary_alias_and_records_challenge() -> None:
    client = FakeLlmClient(
        responses=["VERDICT: CHALLENGE\nCONFIDENCE: 0.4\nThe amount is not in the cited chunk."]
    )
    activities = FakeActivityRepository()
    traces = FakeTraceRepository()
    service = SubagentService(
        llm_client=client, activity_repository=activities, trace_repository=traces
    )
    activity = await service.run_subagent(
        engagement_id=ENGAGEMENT,
        role=SubagentRole.REVIEWER,
        task="Review this draft: payment of $2,321.70 is duplicated [chunk:c1].",
        evidence=_evidence(),
        run_id=RUN,
    )
    assert client.calls[0][0] == "audit-primary"
    assert activity.verdict == SubagentVerdict.CHALLENGE
    assert activity.challenge_notes is not None
    assert len(activities.activities) == 1
    assert len(traces.traces) == 1
    assert traces.traces[0].step_name == "subagent:reviewer"
    assert traces.traces[0].ruled_out[0].claim == "the draft finding as written"


async def test_adjudicator_routes_to_escalation_alias_with_reason() -> None:
    client = FakeLlmClient(responses=["VERDICT: AGREE\nCONFIDENCE: 0.95\nThe finding stands."])
    service = SubagentService(llm_client=client)
    activity = await service.run_subagent(
        engagement_id=ENGAGEMENT,
        role=SubagentRole.ADJUDICATOR,
        task="Decide on the challenged finding.",
        evidence=_evidence(),
        adjudication_reason="disagreement",
    )
    assert client.calls[0][0] == "audit-escalation"
    assert activity.verdict == SubagentVerdict.AGREE


async def test_adjudicator_refused_without_reason() -> None:
    service = SubagentService(llm_client=FakeLlmClient())
    with pytest.raises(ValidationError, match="Adjudication requires a reason"):
        await service.run_subagent(
            engagement_id=ENGAGEMENT,
            role=SubagentRole.ADJUDICATOR,
            task="Decide.",
        )


async def test_adjudicator_refused_with_unknown_reason() -> None:
    service = SubagentService(llm_client=FakeLlmClient())
    with pytest.raises(ValidationError, match="Adjudication requires a reason"):
        await service.run_subagent(
            engagement_id=ENGAGEMENT,
            role=SubagentRole.ADJUDICATOR,
            task="Decide.",
            adjudication_reason="curiosity",
        )


async def test_subagent_refused_when_alias_not_in_gateway() -> None:
    service = SubagentService(
        llm_client=FakeLlmClient(), valid_aliases=frozenset({"audit-primary"})
    )
    with pytest.raises(ValidationError, match="not a valid gateway alias"):
        await service.run_subagent(
            engagement_id=ENGAGEMENT,
            role=SubagentRole.EXPLORER,
            task="Explore.",
        )


async def test_activities_for_run_lists_in_order() -> None:
    client = FakeLlmClient(
        responses=[
            "VERDICT: AGREE\nCONFIDENCE: 0.9\nFirst.",
            "VERDICT: AGREE\nCONFIDENCE: 0.8\nSecond.",
        ]
    )
    activities = FakeActivityRepository()
    service = SubagentService(llm_client=client, activity_repository=activities)
    await service.run_subagent(
        engagement_id=ENGAGEMENT, role=SubagentRole.EXPLORER, task="One.", run_id=RUN
    )
    await service.run_subagent(
        engagement_id=ENGAGEMENT, role=SubagentRole.REVIEWER, task="Two.", run_id=RUN
    )
    listed = await service.activities_for_run(RUN)
    assert [a.role for a in listed] == [SubagentRole.EXPLORER, SubagentRole.REVIEWER]
