"""Unit tests for EvalRunService — citation hygiene cases and the optional judge step.

All against an in-memory fake repository behind the ``EvalRunRepository`` port plus the
``FakeLlmClient`` from ``tests/conftest.py``: no database, no network, no provider key. The
judge-absent path (no client, or an unconfigured provider) is the documented degradation —
the run still completes and persists with ``judge_available: false``.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.application.eval_service import EvalCase, EvalRunService
from agent_orchestrator.domain.entities import EvalRun, PromptMessage, RetrievedChunk
from agent_orchestrator.shared.errors import LlmProviderNotConfiguredError
from tests.conftest import FakeLlmClient


class FakeEvalRunRepository:
    """In-memory ``EvalRunRepository``."""

    def __init__(self) -> None:
        self._runs: dict[str, EvalRun] = {}
        self._next_id = 1

    async def create(self, run: EvalRun) -> EvalRun:
        stored = EvalRun(
            id=f"eval-{self._next_id}",
            engagement_id=run.engagement_id,
            status=run.status,
            case_count=run.case_count,
            pass_count=run.pass_count,
            aggregate=run.aggregate,
            created_by=run.created_by,
            model_alias=run.model_alias,
        )
        self._next_id += 1
        self._runs[stored.id] = stored
        return stored

    async def get_by_id(self, run_id: str) -> EvalRun | None:
        return self._runs.get(run_id)

    async def list_for_engagement(self, engagement_id: str) -> list[EvalRun]:
        return [r for r in self._runs.values() if r.engagement_id == engagement_id]


def _chunks(*chunk_ids: str) -> list[RetrievedChunk]:
    return [
        RetrievedChunk(chunk_id=chunk_id, document_id="doc-1", text=f"Passage {chunk_id}.", rank=i)
        for i, chunk_id in enumerate(chunk_ids)
    ]


async def test_fully_cited_answer_passes_with_full_coverage() -> None:
    service = EvalRunService(repository=FakeEvalRunRepository())

    run = await service.run_evals(
        engagement_id="e1",
        cases=[
            EvalCase(
                answer="Revenue rose [chunk:c1]. Costs fell [chunk:c2].",
                passages=_chunks("c1", "c2"),
            )
        ],
        created_by="user-1",
    )

    assert run.status == "completed"
    assert (run.case_count, run.pass_count) == (1, 1)
    assert run.aggregate["mean_coverage"] == 1.0
    assert run.aggregate["unknown_citation_count"] == 0
    assert run.aggregate["judge_available"] is False
    case = run.aggregate["cases"][0]
    assert case == {
        "case_index": 0,
        "passed": True,
        "coverage": 1.0,
        "unknown_citations": [],
        "unused_passages": [],
        "judge_score": None,
    }


async def test_unknown_citation_fails_the_case() -> None:
    service = EvalRunService(repository=FakeEvalRunRepository())

    run = await service.run_evals(
        engagement_id="e1",
        cases=[
            EvalCase(
                answer="Revenue rose. [chunk:c1] A fabricated claim. [chunk:c99]",
                passages=_chunks("c1"),
            )
        ],
        created_by="user-1",
    )

    assert run.pass_count == 0
    case = run.aggregate["cases"][0]
    assert case["passed"] is False
    assert case["unknown_citations"] == ["c99"]
    assert run.aggregate["unknown_citation_count"] == 1


async def test_low_coverage_fails_the_case_and_reports_unused_passages() -> None:
    service = EvalRunService(repository=FakeEvalRunRepository())

    run = await service.run_evals(
        engagement_id="e1",
        cases=[
            EvalCase(
                answer="Revenue rose. [chunk:c1] Costs fell. Profit grew.",
                passages=_chunks("c1", "c2"),
            )
        ],
        created_by="user-1",
    )

    case = run.aggregate["cases"][0]
    assert case["passed"] is False
    assert case["coverage"] == pytest.approx(1 / 3)
    assert case["unused_passages"] == ["c2"]


async def test_empty_answer_fails() -> None:
    service = EvalRunService(repository=FakeEvalRunRepository())

    run = await service.run_evals(
        engagement_id="e1",
        cases=[EvalCase(answer="   ", passages=_chunks("c1"))],
        created_by="user-1",
    )

    assert run.pass_count == 0
    assert run.aggregate["cases"][0]["coverage"] == 0.0


async def test_judge_absent_without_a_client() -> None:
    service = EvalRunService(repository=FakeEvalRunRepository(), llm_client=None)

    run = await service.run_evals(
        engagement_id="e1",
        cases=[
            EvalCase(answer="Revenue rose. [chunk:c1]", passages=_chunks("c1")),
        ],
        created_by="user-1",
    )

    assert run.aggregate["judge_available"] is False
    assert run.aggregate["cases"][0]["judge_score"] is None
    assert run.pass_count == 1  # the citation check still ran and passed


async def test_judge_runs_when_a_client_is_injected() -> None:
    service = EvalRunService(
        repository=FakeEvalRunRepository(),
        llm_client=FakeLlmClient(default_text="0.85"),
        default_model="fast-model",
    )

    run = await service.run_evals(
        engagement_id="e1",
        cases=[
            EvalCase(answer="Revenue rose. [chunk:c1]", passages=_chunks("c1")),
        ],
        created_by="user-1",
    )

    assert run.aggregate["judge_available"] is True
    assert run.aggregate["cases"][0]["judge_score"] == 0.85


class _UnconfiguredLlmClient:
    """An LLM client whose provider has no key — raises exactly like the real gateway adapter."""

    async def complete(
        self,
        *,
        messages: list[PromptMessage],
        model: str,
        max_tokens: int = 1024,
        temperature: float | None = None,
        residency: str | None = None,
    ) -> object:
        raise LlmProviderNotConfiguredError("No AGENT_LLM_API_KEY is set in the environment.")


async def test_judge_degrades_when_the_provider_is_not_configured() -> None:
    service = EvalRunService(
        repository=FakeEvalRunRepository(),
        llm_client=_UnconfiguredLlmClient(),  # type: ignore[arg-type]
        default_model="fast-model",
    )

    run = await service.run_evals(
        engagement_id="e1",
        cases=[
            EvalCase(answer="Revenue rose. [chunk:c1]", passages=_chunks("c1")),
        ],
        created_by="user-1",
    )

    assert run.status == "completed"
    assert run.pass_count == 1
    assert run.aggregate["judge_available"] is False
    assert run.aggregate["cases"][0]["judge_score"] is None


async def test_run_is_persisted_and_listable() -> None:
    repository = FakeEvalRunRepository()
    service = EvalRunService(repository=repository)

    run = await service.run_evals(
        engagement_id="e1",
        cases=[EvalCase(answer="Revenue rose. [chunk:c1]", passages=_chunks("c1"))],
        created_by="user-1",
    )

    assert await service.get_run(run.id) == run
    assert [r.id for r in await service.list_runs("e1")] == [run.id]
    assert await service.list_runs("other-engagement") == []
    assert await service.get_run("eval-does-not-exist") is None


def test_summarize_eval_runs_by_model_groups_and_averages() -> None:
    """The A/B surface: runs group by the model they measured, with per-model pass rates and
    standing metrics; unlabelled (pre-Wave-1) runs group separately; unmeasured metrics are
    None, never zero."""
    from agent_orchestrator.application.eval_service import summarize_eval_runs_by_model

    runs = [
        EvalRun(
            id="r1",
            engagement_id="e1",
            status="completed",
            case_count=8,
            pass_count=8,
            aggregate={
                "citation_precision": 0.9,
                "citation_recall": 0.8,
                "abstention_rate": 1.0,
                "cost_per_task_usd": 0.01,
                "latency_p50_ms": 100.0,
                "latency_p95_ms": 200.0,
            },
            model_alias="audit-primary",
        ),
        EvalRun(
            id="r2",
            engagement_id="e1",
            status="completed",
            case_count=8,
            pass_count=6,
            aggregate={
                "citation_precision": 0.7,
                "citation_recall": 0.6,
                "abstention_rate": 0.5,
                "cost_per_task_usd": 0.001,
                "latency_p50_ms": 50.0,
                "latency_p95_ms": 90.0,
            },
            model_alias="audit-cheap",
        ),
        EvalRun(
            id="r3",
            engagement_id="e1",
            status="completed",
            case_count=4,
            pass_count=4,
            aggregate={"mean_coverage": 0.9},
            model_alias=None,
        ),
    ]
    summaries = summarize_eval_runs_by_model(runs)
    assert [s["model_alias"] for s in summaries] == [
        "audit-cheap",
        "audit-primary",
        "unlabelled",
    ]
    primary = summaries[1]
    assert primary["pass_rate"] == 1.0
    assert primary["citation_precision"] == 0.9
    assert primary["abstention_rate"] == 1.0
    assert primary["mean_cost_per_task_usd"] == 0.01
    assert primary["latency_p95_ms"] == 200.0
    cheap = summaries[0]
    assert cheap["pass_rate"] == 0.75
    assert cheap["mean_cost_per_task_usd"] == 0.001
    unlabelled = summaries[2]
    assert unlabelled["citation_precision"] is None
    assert unlabelled["mean_citation_coverage"] == 0.9
    assert summarize_eval_runs_by_model([]) == []


async def test_judge_accepts_strict_json_and_rejects_malformed_json() -> None:
    """The Wave 1 judge contract: strict JSON ``{"score", "reason"}`` is validated server-side
    (never trusted raw); a malformed-JSON judge is *unavailable*, not a 0.0 — 0.0 means
    "unsupported", and an unparseable response is not evidence of that."""
    from agent_orchestrator.application.eval_service import EvalCase, EvalRunService

    repository = FakeEvalRunRepository()
    case = EvalCase(
        answer="The total was $2,321.70 [chunk:c-meridian].",
        passages=[
            RetrievedChunk(
                chunk_id="c-meridian",
                document_id="d1",
                text="Meridian invoice INV-10461 totals $2,321.70.",
                rank=0.01,
            )
        ],
    )

    # The fake returns the scripted JSON judge response.
    service = EvalRunService(
        repository=repository,
        llm_client=FakeLlmClient(
            responses=['{"score": 0.9, "reason": "The total matches the passage."}']
        ),
    )
    run = await service.run_evals(engagement_id="e1", cases=[case], created_by="u1")
    assert run.aggregate["judge_available"] is True
    assert run.aggregate["cases"][0]["judge_score"] == 0.9

    # A judge that returns malformed JSON degrades to unavailable.
    service = EvalRunService(
        repository=repository,
        llm_client=FakeLlmClient(responses=['{"score": 2.5, "reason": "x"}']),
    )
    run = await service.run_evals(engagement_id="e1", cases=[case], created_by="u1")
    assert run.aggregate["judge_available"] is False
    assert run.aggregate["cases"][0]["judge_score"] is None

    # Legacy bare-number judge still scores (back-compat with the old prompt).
    service = EvalRunService(
        repository=repository,
        llm_client=FakeLlmClient(responses=["Score: 0.75"]),
    )
    run = await service.run_evals(engagement_id="e1", cases=[case], created_by="u1")
    assert run.aggregate["cases"][0]["judge_score"] == 0.75
