"""Unit tests for Wave 5 transparent reasoning — trace validation,
thinking caps, effort escalation, and context compaction.

All against in-memory fake repositories behind the ports: no database,
no HTTP. The LLM compaction path uses the shared ``FakeLlmClient``;
the deterministic path uses no client at all.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.application.reasoning_service import ReasoningService
from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.domain.reasoning import (
    DEFAULT_RUN_THINKING_CAP_TOKENS,
    CompactionEvent,
    ReasoningTrace,
    RuledOut,
    ThinkingEffort,
    escalate_or_abstain,
    next_effort,
)
from agent_orchestrator.shared.errors import ValidationError
from tests.conftest import FakeLlmClient

ENGAGEMENT = "11111111-1111-1111-1111-111111111111"
RUN = "22222222-2222-2222-2222-222222222222"


class FakeTraceRepository:
    def __init__(self) -> None:
        self.traces: list[ReasoningTrace] = []

    async def record(self, trace: ReasoningTrace) -> ReasoningTrace:
        stored = ReasoningTrace(
            id=f"trace-{len(self.traces) + 1}",
            engagement_id=trace.engagement_id,
            step_name=trace.step_name,
            effort=trace.effort,
            model_alias=trace.model_alias,
            considered=trace.considered,
            ruled_out=trace.ruled_out,
            confidence=trace.confidence,
            what_would_change=trace.what_would_change,
            summary=trace.summary,
            run_id=trace.run_id,
            finding_id=trace.finding_id,
            thinking_tokens=trace.thinking_tokens,
            abstained=trace.abstained,
        )
        self.traces.append(stored)
        return stored

    async def get_by_id(self, trace_id: str) -> ReasoningTrace | None:
        return next((t for t in self.traces if t.id == trace_id), None)

    async def list_for_finding(self, finding_id: str) -> list[ReasoningTrace]:
        return [t for t in self.traces if t.finding_id == finding_id]

    async def list_for_run(self, run_id: str) -> list[ReasoningTrace]:
        return [t for t in self.traces if t.run_id == run_id]

    async def total_thinking_tokens_for_run(self, run_id: str) -> int:
        return sum(t.thinking_tokens for t in self.traces if t.run_id == run_id)


class FakeCompactionRepository:
    def __init__(self) -> None:
        self.events: list[CompactionEvent] = []

    async def record(self, event: CompactionEvent) -> CompactionEvent:
        stored = CompactionEvent(
            id=f"compaction-{len(self.events) + 1}",
            engagement_id=event.engagement_id,
            run_id=event.run_id,
            steps_compacted=event.steps_compacted,
            tokens_before=event.tokens_before,
            tokens_after=event.tokens_after,
            summary=event.summary,
        )
        self.events.append(stored)
        return stored

    async def list_for_run(self, run_id: str) -> list[CompactionEvent]:
        return [e for e in self.events if e.run_id == run_id]


def _trace_kwargs(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "engagement_id": ENGAGEMENT,
        "step_name": "retrieval",
        "effort": ThinkingEffort.MEDIUM,
        "model_alias": "audit-primary",
        "considered": ["step: retrieval", "evidence: chunk-1"],
        "ruled_out": [RuledOut(claim="duplicate payment", reason="amounts differ")],
        "confidence": 0.8,
        "what_would_change": "A second matching invoice.",
        "summary": "The payment matches one invoice only.",
    }
    kwargs.update(overrides)
    return kwargs


def test_trace_rejects_confidence_out_of_range() -> None:
    with pytest.raises(ValueError, match="confidence"):
        ReasoningTrace(id="x", **_trace_kwargs(confidence=1.5))  # type: ignore[arg-type]


def test_trace_rejects_empty_considered() -> None:
    with pytest.raises(ValueError, match="considered"):
        ReasoningTrace(id="x", **_trace_kwargs(considered=[]))  # type: ignore[arg-type]


def test_trace_rejects_thinking_over_step_cap() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        ReasoningTrace(  # type: ignore[arg-type]
            id="x", **_trace_kwargs(effort=ThinkingEffort.LOW, thinking_tokens=4096)
        )


def test_escalation_steps_up_on_low_confidence() -> None:
    effort, abstain = escalate_or_abstain(effort=ThinkingEffort.LOW, confidence=0.4)
    assert effort == ThinkingEffort.MEDIUM
    assert abstain is False


def test_escalation_abstains_at_max_or_below_abstain_threshold() -> None:
    effort, abstain = escalate_or_abstain(effort=ThinkingEffort.MAX, confidence=0.4)
    assert effort is None
    assert abstain is True
    _, abstain_low = escalate_or_abstain(effort=ThinkingEffort.LOW, confidence=0.1)
    assert abstain_low is True
    assert next_effort(ThinkingEffort.MAX) is None


def test_confident_step_does_not_escalate() -> None:
    effort, abstain = escalate_or_abstain(effort=ThinkingEffort.LOW, confidence=0.9)
    assert effort == ThinkingEffort.LOW
    assert abstain is False


async def test_record_trace_marks_abstention_on_low_confidence() -> None:
    service = ReasoningService(trace_repository=FakeTraceRepository())
    trace = await service.record_trace(
        **_trace_kwargs(confidence=0.2),  # type: ignore[arg-type]
    )
    assert trace.abstained is True
    assert trace.confidence == 0.2


async def test_record_trace_enforces_per_run_cap() -> None:
    repo = FakeTraceRepository()
    service = ReasoningService(trace_repository=repo, run_thinking_cap_tokens=1_000)
    await service.record_trace(
        run_id=RUN,
        thinking_tokens=800,
        **_trace_kwargs(),  # type: ignore[arg-type]
    )
    with pytest.raises(ValidationError, match="per-run cap"):
        await service.record_trace(
            run_id=RUN,
            thinking_tokens=300,
            **_trace_kwargs(),  # type: ignore[arg-type]
        )
    assert await repo.total_thinking_tokens_for_run(RUN) == 800


async def test_traces_for_finding_returns_oldest_first() -> None:
    repo = FakeTraceRepository()
    service = ReasoningService(trace_repository=repo)
    finding = "33333333-3333-3333-3333-333333333333"
    await service.record_trace(**_trace_kwargs(finding_id=finding))  # type: ignore[arg-type]
    kwargs = _trace_kwargs(step_name="evaluation", finding_id=finding)
    await service.record_trace(**kwargs)  # type: ignore[arg-type]
    traces = await service.traces_for_finding(finding)
    assert [t.step_name for t in traces] == ["retrieval", "evaluation"]


def test_build_finding_trace_fields_derives_only_from_records() -> None:
    service = ReasoningService()
    fields = service.build_finding_trace_fields(
        step_names=["planner", "retrieval"],
        evidence=[RetrievedChunk(chunk_id="c1", document_id="d1", text="t", rank=0.01)],
        evaluation_score=0.75,
        draft_summary="Draft summary.",
    )
    assert fields["confidence"] == 0.75
    assert "step: planner" in fields["considered"]
    assert "evidence: c1" in fields["considered"]
    assert fields["summary"] == "Draft summary."
    # No evaluation score means no invented confidence.
    fields_none = service.build_finding_trace_fields(
        step_names=[], evidence=[], evaluation_score=None, draft_summary="x"
    )
    assert fields_none["confidence"] == 0.0


async def test_compact_run_deterministic_summary_without_llm() -> None:
    repo = FakeCompactionRepository()
    service = ReasoningService(compaction_repository=repo)
    event = await service.compact_run(
        engagement_id=ENGAGEMENT,
        run_id=RUN,
        steps=[
            {"node_name": "planner", "status": "succeeded", "output_keys": ["plan"]},
            {"node_name": "retrieval", "status": "succeeded", "output_keys": ["evidence"]},
        ],
        tokens_before=50_000,
    )
    assert event.steps_compacted == 2
    assert event.tokens_before == 50_000
    assert event.tokens_after < event.tokens_before
    assert "planner" in event.summary
    assert "retrieval" in event.summary
    assert "no model was involved" in event.summary


async def test_compact_run_llm_summary_uses_cheap_tier() -> None:
    client = FakeLlmClient(responses=["Compacted summary of the run."])
    service = ReasoningService(compaction_repository=FakeCompactionRepository(), llm_client=client)
    event = await service.compact_run(
        engagement_id=ENGAGEMENT,
        run_id=RUN,
        steps=[{"node_name": "planner", "status": "succeeded", "output_keys": ["plan"]}],
        tokens_before=10_000,
    )
    assert event.summary == "Compacted summary of the run."
    assert client.calls[0][0] == "audit-cheap"


async def test_compact_run_rejects_empty_steps() -> None:
    service = ReasoningService(compaction_repository=FakeCompactionRepository())
    with pytest.raises(ValidationError, match="at least one step"):
        await service.compact_run(engagement_id=ENGAGEMENT, run_id=RUN, steps=[], tokens_before=0)


def test_default_run_cap_is_documented_value() -> None:
    assert DEFAULT_RUN_THINKING_CAP_TOKENS == 100_000
