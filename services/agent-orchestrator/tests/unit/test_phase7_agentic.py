"""Unit tests for Phase 7 — agentic AI at scale: durable step traces,
the admin kill-switch, the explicit role registry, and the metered client's
halt gate.

All against the real compiled graph with an in-memory checkpointer, a fake
LLM client, and fake repositories — no database, no network, no live LLM.
"""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent_orchestrator.application.metered_llm_client import MeteredLlmClient
from agent_orchestrator.application.orchestrator import OrchestrationService
from agent_orchestrator.domain.agents import (
    ROLE_DEFINITIONS,
    AgentRole,
    HitlDecision,
    RunStatus,
    role_definition,
)
from agent_orchestrator.domain.entities import KillSwitchEvent, RetrievedChunk, RunStep
from agent_orchestrator.domain.usage import UsageLedger
from agent_orchestrator.shared.errors import KillSwitchActiveError
from tests.conftest import FakeApiClient, FakeLlmClient
from tests.unit.test_orchestrator import FakeHitlRepository, FakeRunRepository


class FakeStepRepository:
    def __init__(self) -> None:
        self.steps: list[RunStep] = []

    async def record_step(self, step: RunStep) -> RunStep:
        stored = RunStep(**{**step.__dict__, "id": step.id or f"step-{len(self.steps) + 1}"})
        self.steps.append(stored)
        return stored

    async def list_steps(self, run_id: str) -> list[RunStep]:
        return [s for s in self.steps if s.run_id == run_id]


class FakeKillSwitchRepository:
    def __init__(self) -> None:
        self.events: list[KillSwitchEvent] = []

    async def is_active(self) -> bool:
        return self.events[-1].active if self.events else False

    async def record_event(self, *, active: bool, actor_id: str, reason: str) -> KillSwitchEvent:
        event = KillSwitchEvent(
            id=f"ks-{len(self.events) + 1}",
            active=active,
            actor_id=actor_id,
            reason=reason,
        )
        self.events.append(event)
        return event

    async def latest_event(self) -> KillSwitchEvent | None:
        return self.events[-1] if self.events else None


def _service(
    llm: FakeLlmClient,
    run_repository: FakeRunRepository,
    steps: FakeStepRepository | None = None,
    kill_switch: FakeKillSwitchRepository | None = None,
) -> OrchestrationService:
    return OrchestrationService(
        llm_client=llm,
        api_client=FakeApiClient(
            chunks=[
                RetrievedChunk(chunk_id="c1", document_id="d1", text="a cited draft", rank=0.5)
            ],
        ),
        run_repository=run_repository,
        hitl_repository=FakeHitlRepository(),
        checkpointer=InMemorySaver(),
        default_model="fast-model",
        max_replans=2,
        step_repository=steps,
        kill_switch=kill_switch,
    )


def _clean_run_llm() -> FakeLlmClient:
    return FakeLlmClient(
        default_text="a cited draft", responses=['["retrieval"]', "a cited draft", "0.95"]
    )


# ---------------------------------------------------------------- step traces


async def test_start_run_records_a_step_per_node() -> None:
    runs = FakeRunRepository()
    steps = FakeStepRepository()
    service = _service(_clean_run_llm(), runs, steps=steps)

    run = await service.start_run(
        engagement_id="e1", use_case="control_test", task="Investigate", initiated_by="u1"
    )

    assert run.status == RunStatus.AWAITING_HUMAN_REVIEW
    recorded = await steps.list_steps(run.id)
    assert recorded, "no steps were recorded"
    names = [s.node_name for s in recorded]
    assert "planner" in names
    assert "retrieval" in names
    assert [s.sequence for s in recorded] == list(range(1, len(recorded) + 1))
    assert all(s.status == "succeeded" for s in recorded)
    assert all(s.duration_ms is not None and s.duration_ms >= 0 for s in recorded)
    assert all(s.engagement_id == "e1" for s in recorded)
    # Only state keys are stored — never values (evidence text stays in the checkpoint).
    assert all(isinstance(s.output_keys, list) for s in recorded)


async def test_resume_records_report_generation_step() -> None:
    runs = FakeRunRepository()
    steps = FakeStepRepository()
    service = _service(_clean_run_llm(), runs, steps=steps)

    run = await service.start_run(
        engagement_id="e1", use_case="control_test", task="Investigate", initiated_by="u1"
    )
    before = len(await steps.list_steps(run.id))
    status = await service.resume_after_review(run_id=run.id, decision=HitlDecision.APPROVE)

    assert status == RunStatus.COMPLETED
    recorded = await steps.list_steps(run.id)
    assert len(recorded) > before
    assert "report_generation" in [s.node_name for s in recorded[before:]]


async def test_failed_run_records_a_failed_step() -> None:
    runs = FakeRunRepository()
    steps = FakeStepRepository()
    # An LLM that raises on the very first (Planner) call.
    failing = FakeLlmClient(default_text="x", responses=[])
    failing.complete = _raising_complete  # type: ignore[method-assign]
    service = _service(failing, runs, steps=steps)

    with pytest.raises(RuntimeError, match="provider down"):
        await service.start_run(
            engagement_id="e1", use_case="control_test", task="Investigate", initiated_by="u1"
        )
    run = (await runs.list_runs("e1"))[0]
    assert run.status == RunStatus.FAILED
    recorded = await steps.list_steps(run.id)
    assert recorded and recorded[-1].status == "failed"
    assert recorded[-1].error is not None and "provider down" in recorded[-1].error


async def _raising_complete(*args: object, **kwargs: object) -> object:
    raise RuntimeError("provider down")


# ---------------------------------------------------------------- kill-switch


async def test_kill_switch_blocks_start_and_resume() -> None:
    runs = FakeRunRepository()
    steps = FakeStepRepository()
    kill_switch = FakeKillSwitchRepository()
    await kill_switch.record_event(active=True, actor_id="admin-1", reason="incident 42")
    service = _service(_clean_run_llm(), runs, steps=steps, kill_switch=kill_switch)

    with pytest.raises(KillSwitchActiveError):
        await service.start_run(
            engagement_id="e1", use_case="control_test", task="Investigate", initiated_by="u1"
        )
    assert await runs.list_runs("e1") == []
    assert steps.steps == []

    # Disengage: the same service now runs.
    await kill_switch.record_event(active=False, actor_id="admin-1", reason="resolved")
    assert await kill_switch.is_active() is False
    run = await service.start_run(
        engagement_id="e1", use_case="control_test", task="Investigate", initiated_by="u1"
    )
    assert run.status == RunStatus.AWAITING_HUMAN_REVIEW


async def test_kill_switch_history_is_append_only() -> None:
    kill_switch = FakeKillSwitchRepository()
    assert await kill_switch.latest_event() is None
    assert await kill_switch.is_active() is False
    await kill_switch.record_event(active=True, actor_id="a1", reason="stop")
    await kill_switch.record_event(active=False, actor_id="a1", reason="go")
    assert len(kill_switch.events) == 2
    assert kill_switch.events[0].active is True
    assert kill_switch.events[1].active is False


async def test_metered_client_refuses_calls_while_halted() -> None:
    inner = FakeLlmClient(default_text="hello")
    halted_client = MeteredLlmClient(inner, UsageLedger(), halted=True)
    with pytest.raises(KillSwitchActiveError):
        await halted_client.complete(messages=[], model="fast-model")
    assert inner.calls == []

    live_client = MeteredLlmClient(inner, UsageLedger(), halted=False)
    response = await live_client.complete(messages=[], model="fast-model")
    assert response.text == "hello"


# ---------------------------------------------------------------- role registry


def test_role_registry_covers_every_role() -> None:
    roles = [d.role for d in ROLE_DEFINITIONS]
    assert set(roles) == set(AgentRole)
    assert len(roles) == len(set(roles))  # no duplicates


def test_role_registry_facts() -> None:
    planner = role_definition(AgentRole.PLANNER)
    assert planner.calls_llm is True
    assert planner.tools == ("plan",)
    guardrail = role_definition(AgentRole.GUARDRAIL)
    assert guardrail.calls_llm is False
    ray = role_definition(AgentRole.RAY_ACTIONS)
    assert "generate_report" in ray.tools
    report = role_definition(AgentRole.REPORT_GENERATION)
    assert "submit_finding_draft" in report.tools
    with pytest.raises(KeyError):
        role_definition("not-a-role")  # type: ignore[arg-type]


# --- Wave 1: per-task models + residency reach the nodes ---


async def test_nodes_route_each_task_to_its_configured_model() -> None:
    """The planner calls the orchestration alias, retrieval the RAG alias, fraud detection
    the classification alias — and every call carries the engagement's residency, so an
    AU-only engagement's node calls all go through the AU-only router."""
    from agent_orchestrator.application.graph import GraphState
    from agent_orchestrator.application.nodes import AgentNodes

    llm = FakeLlmClient(responses=['["retrieval"]'])
    nodes = AgentNodes(
        llm,
        FakeApiClient(),
        default_model="audit-primary",
        task_models={
            "orchestration": "audit-escalation",
            "rag": "audit-long-doc",
            "classification": "audit-cheap",
        },
        residency="au-only",
    )
    state: GraphState = {
        "task": "Investigate",
        "messages": [],
        "engagement_id": "e1",
    }
    await nodes.planner(state)
    assert llm.calls[-1][0] == "audit-escalation"  # planner -> orchestration
    assert llm.last_residency == "au-only"

    from agent_orchestrator.domain.entities import RetrievedChunk

    llm2 = FakeLlmClient(responses=["a cited draft"])
    nodes2 = AgentNodes(
        llm2,
        FakeApiClient(
            chunks=[
                RetrievedChunk(
                    chunk_id="c1",
                    document_id="d1",
                    text="Meridian invoice INV-10461 totals $2,321.70.",
                    rank=0.01,
                )
            ]
        ),
        default_model="audit-primary",
        task_models={"rag": "audit-long-doc"},
        residency="au-only",
    )
    await nodes2.retrieval({**state, "plan": ["retrieval"]})
    assert llm2.calls[-1][0] == "audit-long-doc"  # retrieval -> rag
    assert llm2.last_residency == "au-only"


async def test_nodes_default_to_the_single_model_without_task_models() -> None:
    """No task models configured (the pre-Wave-1 shape): every node runs the default model
    and no residency is forwarded — existing callers are unaffected."""
    from agent_orchestrator.application.nodes import AgentNodes

    llm = FakeLlmClient(responses=['["retrieval"]'])
    nodes = AgentNodes(llm, FakeApiClient(), default_model="audit-primary")
    await nodes.planner({"task": "Investigate", "messages": []})
    assert llm.calls[-1][0] == "audit-primary"
    assert llm.last_residency is None


# --- Wave 1: finding cost attribution ---


async def test_guardrail_out_attributes_the_last_model_call_to_the_finding() -> None:
    """The finding submitted by ``guardrail_out`` carries the last model call before
    submission — its serving alias, that single call's priced cost, and the fallback flag.
    The cost is that one call's, not the run's total."""
    from agent_orchestrator.application.nodes import AgentNodes
    from agent_orchestrator.domain.entities import RetrievedChunk

    llm = FakeLlmClient(responses=["a cited draft"])
    api = FakeApiClient(
        chunks=[
            RetrievedChunk(
                chunk_id="c1",
                document_id="d1",
                text="Meridian invoice INV-10461 totals $2,321.70.",
                rank=0.01,
            )
        ]
    )
    nodes = AgentNodes(
        llm,
        api,
        default_model="audit-primary",
        prices_per_million={"audit-primary": (2.00, 10.00)},
    )
    state = {
        "task": "Investigate Meridian duplicates",
        "messages": [],
        "engagement_id": "e1",
        "plan": ["retrieval"],
    }
    await nodes.retrieval(state)
    assert llm.calls[-1][0] == "audit-primary"

    # A fabricated engineered context + evidence, as the graph would have built them.
    out = await nodes.guardrail_out(
        {
            **state,
            "engineered_context": "Meridian invoice INV-10461 totals $2,321.70.",
            "evidence_retrieval": [
                {"chunks": [api.chunks[0].__dict__]},
            ],
        }
    )
    assert out["submitted_finding_id"] == api.next_finding_id
    submitted = api.submitted[-1]
    assert submitted["ai_model"] == "audit-primary"
    # FakeLlmClient reports 10 in / 10 out tokens: (10 x $2 + 10 x $10) / 1M.
    assert submitted["ai_cost_usd"] == pytest.approx(0.00012)
    assert submitted["ai_fallback_used"] is False


async def test_guardrail_out_reports_no_cost_when_the_model_is_unpriced() -> None:
    """Unknown cost is reported as no cost, never 0.0 — and the finding still submits."""
    from agent_orchestrator.application.nodes import AgentNodes
    from agent_orchestrator.domain.entities import RetrievedChunk

    llm = FakeLlmClient(responses=["a cited draft"])
    api = FakeApiClient(
        chunks=[
            RetrievedChunk(
                chunk_id="c1",
                document_id="d1",
                text="Meridian invoice INV-10461 totals $2,321.70.",
                rank=0.01,
            )
        ]
    )
    nodes = AgentNodes(llm, api, default_model="audit-primary", prices_per_million={})
    state = {
        "task": "Investigate",
        "messages": [],
        "engagement_id": "e1",
        "plan": ["retrieval"],
    }
    await nodes.retrieval(state)
    out = await nodes.guardrail_out(
        {
            **state,
            "engineered_context": "Meridian invoice INV-10461 totals $2,321.70.",
            "evidence_retrieval": [{"chunks": [api.chunks[0].__dict__]}],
        }
    )
    assert out["submitted_finding_id"] == api.next_finding_id
    assert api.submitted[-1]["ai_model"] == "audit-primary"
    assert api.submitted[-1]["ai_cost_usd"] is None
