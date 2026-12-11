"""Unit tests for the Wave 5 graph wiring — the constitution preamble
in system prompts, the hook gate in ``guardrail_out``, the reasoning
trace recorded with a submitted finding, and the compaction trigger in
``_drive_graph``.

All against fake LLM / API clients and in-memory repositories: no
database, no HTTP, no real model.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from agent_orchestrator.application.hooks import HookRunner
from agent_orchestrator.application.nodes import AgentNodes
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.application.reasoning_service import ReasoningService
from agent_orchestrator.domain.agents import AgentRole
from agent_orchestrator.domain.reasoning import CompactionEvent, ReasoningTrace
from agent_orchestrator.shared.errors import ValidationError
from tests.conftest import FakeApiClient, FakeLlmClient

ENGAGEMENT = "11111111-1111-1111-1111-111111111111"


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
        return sum(t.thinking_tokens for t in self.traces if t.run_id == run_id)


class FakeCompactionRepository:
    def __init__(self) -> None:
        self.events: list[CompactionEvent] = []

    async def record(self, event: CompactionEvent) -> CompactionEvent:
        self.events.append(event)
        return event

    async def list_for_run(self, run_id: str) -> list[CompactionEvent]:
        return [e for e in self.events if e.run_id == run_id]


class FakeRunRepository:
    async def create_run(self, run):  # type: ignore[no-untyped-def]
        return run

    async def get_run(self, run_id: str):  # type: ignore[no-untyped-def]
        return None

    async def set_status(self, run_id: str, status):  # type: ignore[no-untyped-def]
        return None

    async def list_runs(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return []


class FakeHitlRepository:
    async def open_interrupt(self, interrupt):  # type: ignore[no-untyped-def]
        return interrupt

    async def get_interrupt(self, interrupt_id: str):  # type: ignore[no-untyped-def]
        return None

    async def resolve(self, interrupt_id: str, **kwargs):  # type: ignore[no-untyped-def]
        raise ValidationError("no interrupt")

    async def list_open_for_run(self, run_id: str):  # type: ignore[no-untyped-def]
        return []

    async def list_all_for_engagement(self, engagement_id: str):  # type: ignore[no-untyped-def]
        return []


_CHUNK = {
    "chunk_id": "c1",
    "document_id": "d1",
    "text": "Invoice INV-10456 for $2,321.70 from Meridian Supplies was paid twice.",
    "rank": 0.01,
}


def _state(engineered_context: str) -> dict[str, Any]:
    return {
        "engagement_id": ENGAGEMENT,
        "run_id": "run-1",
        "task": "Investigate duplicate payments",
        "engineered_context": engineered_context,
        "evidence_retrieval": [{"agent": "retrieval", "draft": "x", "chunks": [_CHUNK]}],
        "evaluation_score": 0.9,
        "prompt_versions": {"retrieval": "default-retrieval"},
    }


async def test_constitution_preamble_is_prepended_to_system_prompts() -> None:
    nodes = AgentNodes(
        FakeLlmClient(),
        FakeApiClient(),
        default_model="fast-model",
        constitution_preamble="# Audit Constitution\nGround every claim.",
    )
    prompt, label = await nodes._system_prompt(AgentRole.PLANNER)
    assert prompt.startswith("# Audit Constitution (enforced")
    assert "Ground every claim." in prompt
    assert "You are the Planner" in prompt
    assert label == "default-planner"


async def test_no_preamble_means_prompt_unchanged() -> None:
    nodes = AgentNodes(FakeLlmClient(), FakeApiClient(), default_model="fast-model")
    prompt, _ = await nodes._system_prompt(AgentRole.PLANNER)
    assert prompt.startswith("You are the Planner")


async def test_guardrail_out_blocks_uncited_draft_and_submits_nothing() -> None:
    api = FakeApiClient()
    traces = FakeTraceRepository()
    nodes = AgentNodes(
        FakeLlmClient(),
        api,
        default_model="fast-model",
        hook_runner=HookRunner(),
        reasoning_service=ReasoningService(trace_repository=traces),
    )
    result = await nodes.guardrail_out(_state("The vendor is fraudulent and must be reported."))
    assert api.submitted == []
    assert "submitted_finding_id" not in result
    assert any(
        flag.get("severity") == "violation" and flag.get("kind") == "hook_block"
        for flag in result["guardrail_flags"]
    )
    assert traces.traces == []


async def test_guardrail_out_submits_and_records_trace_when_hooks_pass() -> None:
    api = FakeApiClient()
    traces = FakeTraceRepository()
    nodes = AgentNodes(
        FakeLlmClient(),
        api,
        default_model="fast-model",
        hook_runner=HookRunner(),
        reasoning_service=ReasoningService(trace_repository=traces),
    )
    result = await nodes.guardrail_out(
        _state(
            "Invoice INV-10456 for $2,321.70 from Meridian Supplies " "was paid twice [chunk:c1]."
        )
    )
    assert result["submitted_finding_id"] == "finding-1"
    assert len(api.submitted) == 1
    assert len(traces.traces) == 1
    trace = traces.traces[0]
    assert trace.finding_id == "finding-1"
    assert trace.step_name == "guardrail_out"
    assert trace.confidence == 0.9
    assert "evidence: c1" in trace.considered


class _FakeGraph:
    """A graph stand-in whose ``astream`` yields one node event per
    recorded step — enough to drive ``_drive_graph``'s step recording
    and compaction trigger without a real LangGraph."""

    def __init__(self, node_names: list[str]) -> None:
        self._node_names = node_names

    async def astream(
        self, payload: Any, config: Any, *, stream_mode: str
    ) -> AsyncIterator[dict[str, dict[str, Any]]]:
        for name in self._node_names:
            yield {name: {"output": "x"}}


async def test_drive_graph_compacts_once_at_threshold() -> None:
    compactions = FakeCompactionRepository()
    reasoning = ReasoningService(compaction_repository=compactions)
    service = OrchestrationService(
        llm_client=FakeLlmClient(),
        api_client=FakeApiClient(),
        run_repository=FakeRunRepository(),  # type: ignore[arg-type]
        hitl_repository=FakeHitlRepository(),  # type: ignore[arg-type]
        checkpointer=InMemorySaver(),
        default_model="fast-model",
        max_replans=2,
        reasoning_service=reasoning,
        compaction_step_threshold=2,
    )
    await service._drive_graph(
        {},
        {"configurable": {"thread_id": "run-1"}},
        run_id="run-1",
        engagement_id=ENGAGEMENT,
        graph=_FakeGraph(["planner", "retrieval", "evaluation", "guardrail_out"]),
    )
    assert len(compactions.events) == 1
    event = compactions.events[0]
    assert event.run_id == "run-1"
    assert event.steps_compacted >= 2
    assert "planner" in event.summary


async def test_drive_graph_does_not_compact_below_threshold() -> None:
    compactions = FakeCompactionRepository()
    reasoning = ReasoningService(compaction_repository=compactions)
    service = OrchestrationService(
        llm_client=FakeLlmClient(),
        api_client=FakeApiClient(),
        run_repository=FakeRunRepository(),  # type: ignore[arg-type]
        hitl_repository=FakeHitlRepository(),  # type: ignore[arg-type]
        checkpointer=InMemorySaver(),
        default_model="fast-model",
        max_replans=2,
        reasoning_service=reasoning,
        compaction_step_threshold=50,
    )
    await service._drive_graph(
        {},
        {"configurable": {"thread_id": "run-1"}},
        run_id="run-1",
        engagement_id=ENGAGEMENT,
        graph=_FakeGraph(["planner", "retrieval"]),
    )
    assert compactions.events == []
