"""Unit tests for run provenance (Wave 2, item 3).

Provenance is a read-only assembly over persisted data, so these tests pin
what it shows and what it refuses: the run, its step trace, the prompt
versions each node actually ran on (plus the versions active now), guardrail
flags, human decisions, the graph's evaluation score, the AI config snapshot
the run started under, the usage since the run started, and the latest
standing-eval run — and a 404 (never a leak) for a run from another
engagement. A second test proves the snapshot actually lands in checkpoint
state through a real graph run.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent_orchestrator.application.provenance import ProvenanceService
from agent_orchestrator.domain.agents import (
    AgentRole,
    HitlDecision,
    PromptVersionStatus,
    RunStatus,
)
from agent_orchestrator.domain.entities import (
    AgentRun,
    AiConfig,
    EvalRun,
    HitlInterrupt,
    PromptVersion,
    RetrievedChunk,
    RunStep,
)
from agent_orchestrator.domain.usage import ModelUsageSummary
from agent_orchestrator.shared.errors import NotFoundError
from tests.conftest import FakeApiClient, FakeLlmClient
from tests.unit.test_ai_config import FakeAiConfigRepository
from tests.unit.test_orchestrator import FakeHitlRepository, FakeRunRepository


class FakeStepRepository:
    def __init__(self, steps: list[RunStep] | None = None) -> None:
        self._steps = list(steps or [])

    async def record_step(self, step: RunStep) -> RunStep:
        self._steps.append(step)
        return step

    async def list_steps(self, run_id: str) -> list[RunStep]:
        return [s for s in self._steps if s.run_id == run_id]


class FakeHitlRepositoryAll(FakeHitlRepository):
    async def list_all_for_engagement(self, engagement_id: str) -> list[HitlInterrupt]:
        return [i for i in self._interrupts.values() if i.engagement_id == engagement_id]


class FakePromptService:
    def __init__(self, active: dict[AgentRole, PromptVersion] | None = None) -> None:
        self._active = active or {}

    async def get_active(self, role: AgentRole) -> PromptVersion | None:
        return self._active.get(role)


class FakeEvalRunService:
    def __init__(self, runs: list[EvalRun] | None = None) -> None:
        self._runs = list(runs or [])

    async def list_runs(self, engagement_id: str) -> list[EvalRun]:
        return [r for r in self._runs if r.engagement_id == engagement_id]

    async def get_run(self, run_id: str) -> EvalRun | None:
        return next((r for r in self._runs if r.id == run_id), None)


class FakeUsageService:
    def __init__(self, summaries: dict[str, ModelUsageSummary] | None = None) -> None:
        self._summaries = summaries or {}

    async def summarize(self, engagement_id: str, **kwargs: object) -> dict[str, ModelUsageSummary]:
        return dict(self._summaries)


class FakeAiConfigService:
    def __init__(self, config: AiConfig | None = None) -> None:
        self._config = config

    async def get_config(self, engagement_id: str) -> AiConfig:
        return self._config or AiConfig.defaults(engagement_id)


def _run() -> AgentRun:
    return AgentRun(
        id="run-1",
        engagement_id="e1",
        use_case="control_test",
        status=RunStatus.AWAITING_HUMAN_REVIEW,
        initiated_by="u1",
        task="Investigate the duplicate payments.",
        created_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
    )


def _provenance_service(
    *,
    run_repository: FakeRunRepository | None = None,
    steps: list[RunStep] | None = None,
    interrupts: list[HitlInterrupt] | None = None,
    active_prompts: dict[AgentRole, PromptVersion] | None = None,
    eval_runs: list[EvalRun] | None = None,
    usage: dict[str, ModelUsageSummary] | None = None,
    config: AiConfig | None = None,
) -> ProvenanceService:
    runs = run_repository or FakeRunRepository()
    hitl = FakeHitlRepositoryAll()
    for interrupt in interrupts or []:
        hitl._interrupts[interrupt.id] = interrupt
    return ProvenanceService(
        run_repository=runs,
        step_repository=FakeStepRepository(steps),
        hitl_repository=hitl,
        prompt_service=FakePromptService(active_prompts),  # type: ignore[arg-type]
        eval_run_service=FakeEvalRunService(eval_runs),  # type: ignore[arg-type]
        usage_service=FakeUsageService(usage),  # type: ignore[arg-type]
        ai_config_service=FakeAiConfigService(config),  # type: ignore[arg-type]
        prices_per_million={"primary-model": (2.50, 10.00)},
    )


_STATE = {
    "prompt_versions": {
        "planner": "stored-planner",
        "retrieval": "default-retrieval",
    },
    "guardrail_flags": [{"severity": "info", "message": "pii redacted"}],
    "evaluation_score": 0.95,
    "ai_config": {
        "model_primary": "primary-model",
        "model_fast": "fast-model",
        "top_k": 8,
        "guardrail_strictness": "strict",
        "temperature": 0.2,
        "daily_budget_usd": 10.0,
    },
}


async def test_provenance_assembles_everything() -> None:
    runs = FakeRunRepository()
    runs._runs["run-1"] = _run()
    steps = [
        RunStep(
            id="s1",
            run_id="run-1",
            engagement_id="e1",
            sequence=1,
            node_name="planner",
            status="succeeded",
            duration_ms=120,
            output_keys=["plan"],
        )
    ]
    interrupts = [
        HitlInterrupt(
            id="i1",
            run_id="run-1",
            engagement_id="e1",
            step_name="hitl",
            decision=HitlDecision.APPROVE,
            reviewer_id="u2",
            reason="looks right",
            resolved_at=datetime(2026, 12, 3, 11, 0, tzinfo=UTC),
        )
    ]
    active_prompts = {
        AgentRole.PLANNER: PromptVersion(
            id="stored-planner",
            role=AgentRole.PLANNER,
            version=3,
            content="plan",
            model_alias="primary-model",
            status=PromptVersionStatus.ACTIVE,
        )
    }
    eval_runs = [
        EvalRun(
            id="eval-1",
            engagement_id="e1",
            status="completed",
            case_count=6,
            pass_count=6,
            aggregate={
                "eval_kind": "standing",
                "answer_available": True,
                "by_query_type": {"exact_number": {"retrieval_recall": 1.0}},
                "rule_metrics": {"labels_available": True, "rules": []},
            },
            created_at=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        )
    ]
    usage = {
        "primary-model": ModelUsageSummary(
            model_alias="primary-model",
            calls=4,
            prompt_tokens=1000,
            completion_tokens=500,
            mean_latency_ms=100.0,
            p95_latency_ms=200.0,
            cost_usd=0.01,
        )
    }
    service = _provenance_service(
        run_repository=runs,
        steps=steps,
        interrupts=interrupts,
        active_prompts=active_prompts,
        eval_runs=eval_runs,
        usage=usage,
    )

    data = await service.get_run_provenance(
        engagement_id="e1", run_id="run-1", state_values=dict(_STATE)
    )

    assert data["run_id"] == "run-1"
    assert data["status"] == "awaiting_human_review"
    assert len(data["steps"]) == 1
    assert data["steps"][0]["node_name"] == "planner"
    assert data["prompt_versions_used"] == {
        "planner": "stored-planner",
        "retrieval": "default-retrieval",
    }
    assert data["active_prompt_versions"]["planner"]["version"] == 3
    assert data["guardrail_flags"] == [{"severity": "info", "message": "pii redacted"}]
    assert data["hitl_decisions"][0]["decision"] == "approve"
    assert data["evaluation_score"] == 0.95
    assert data["ai_config_at_run_time"]["top_k"] == 8
    assert data["ai_config_at_run_time"]["guardrail_strictness"] == "strict"
    assert data["current_ai_config"]["model_primary"] == "audit-primary"
    assert data["usage_since_run_start"]["total_calls"] == 4
    assert data["usage_since_run_start"]["total_tokens"] == 1500
    assert data["usage_since_run_start"]["total_cost_usd"] == 0.01
    assert data["latest_standing_eval"]["run_id"] == "eval-1"
    assert data["latest_standing_eval"]["pass_count"] == 6


async def test_provenance_404s_for_wrong_engagement() -> None:
    runs = FakeRunRepository()
    runs._runs["run-1"] = _run()
    service = _provenance_service(run_repository=runs)
    with pytest.raises(NotFoundError):
        await service.get_run_provenance(engagement_id="e2", run_id="run-1", state_values={})


async def test_provenance_reports_missing_pieces_as_missing() -> None:
    runs = FakeRunRepository()
    runs._runs["run-1"] = _run()
    service = _provenance_service(run_repository=runs)
    data = await service.get_run_provenance(engagement_id="e1", run_id="run-1", state_values={})
    assert data["steps"] == []
    assert data["prompt_versions_used"] == {}
    assert data["guardrail_flags"] == []
    assert data["hitl_decisions"] == []
    assert data["evaluation_score"] is None
    assert data["ai_config_at_run_time"] is None
    assert data["latest_standing_eval"] is None
    assert data["usage_since_run_start"]["total_calls"] == 0
    assert data["usage_since_run_start"]["total_cost_usd"] == 0.0


async def test_run_state_carries_ai_config_snapshot() -> None:
    """A real graph run (in-memory checkpointer, scripted LLM) leaves the
    AI config snapshot in its checkpoint state, so provenance can read it
    back."""
    from agent_orchestrator.application.orchestrator import OrchestrationService

    config = AiConfig(
        engagement_id="e1",
        model_primary="primary-model",
        top_k=7,
        guardrail_strictness="strict",
        temperature=0.3,
    )
    service = OrchestrationService(
        llm_client=FakeLlmClient(
            default_text="a cited draft",
            responses=['["retrieval"]', "a cited draft", "0.95"],
        ),
        api_client=FakeApiClient(
            chunks=[RetrievedChunk(chunk_id="c1", document_id="d1", text="a cited draft", rank=0.5)]
        ),
        run_repository=FakeRunRepository(),
        hitl_repository=FakeHitlRepository(),
        checkpointer=InMemorySaver(),
        default_model="primary-model",
        max_replans=2,
        ai_config_repository=FakeAiConfigRepository(config),
    )
    run = await service.start_run(
        engagement_id="e1",
        use_case="control_test",
        task="Investigate",
        initiated_by="u1",
    )
    state = await service.get_run_state(run.id)
    assert state["ai_config"]["top_k"] == 7
    assert state["ai_config"]["guardrail_strictness"] == "strict"
    assert state["ai_config"]["temperature"] == 0.3
    assert state["prompt_versions"]["planner"] == "default-planner"
