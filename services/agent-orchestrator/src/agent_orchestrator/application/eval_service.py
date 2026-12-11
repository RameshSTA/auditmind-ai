"""Retrieval-eval runs — deterministic citation hygiene over caller-supplied cases,
persisted as ``agent.eval_runs`` rows.

Each case is scored by :func:`application.retrieval_eval.evaluate_citations` (every
``[chunk:<id>]`` citation must resolve to a supplied passage, and at least half the answer's
sentences must carry a citation). The LLM-as-judge score is *optional*: when an
:class:`LlmClient` is injected and its provider is configured, each case also gets a judge
score from the same judge prompt the Evaluation node uses (``nodes._EVALUATION_SYSTEM_PROMPT``,
parsed by ``nodes._parse_evaluation_score``); when no client is injected — or the provider is
not configured (``LlmProviderNotConfiguredError``) — the run still completes with
``judge_available: false`` and ``judge_score: null`` per case, rather than failing the whole
run for want of a model key. A judge call that fails for any *other* reason propagates: a
misconfigured-or-down provider is a real error, not an absent one.

This is deliberately separate from :class:`application.evaluation.EvaluationService`, which
aggregates already-recorded runs/HITL decisions and never grades an answer — the two share
only the word "evaluation".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_orchestrator.application.json_validation import parse_judge_response
from agent_orchestrator.application.prompt_adapters import (
    EVAL_JUDGE_PROMPT,
    render_portable,
)
from agent_orchestrator.application.retrieval_eval import evaluate_citations
from agent_orchestrator.domain.entities import EvalRun, PromptMessage, RetrievedChunk
from agent_orchestrator.domain.ports import EvalRunRepository, LlmClient
from agent_orchestrator.shared.errors import (
    GuardrailViolationError,
    KillSwitchActiveError,
    LlmProviderNotConfiguredError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class EvalCase:
    """One caller-supplied case: an answer plus the passages it claims to cite."""

    answer: str
    passages: list[RetrievedChunk]


@dataclass(frozen=True)
class EvalCaseResult:
    """The per-case result — the exact shape the ``POST .../evals/run`` response renders."""

    case_index: int
    passed: bool
    coverage: float
    unknown_citations: tuple[str, ...]
    unused_passages: tuple[str, ...]
    judge_score: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_index": self.case_index,
            "passed": self.passed,
            "coverage": self.coverage,
            "unknown_citations": list(self.unknown_citations),
            "unused_passages": list(self.unused_passages),
            "judge_score": self.judge_score,
        }


class EvalRunService:
    """Runs citation-hygiene evals over supplied cases and persists the run.

    ``llm_client`` is optional: with none (or an unconfigured provider) the judge step is
    skipped per case and the run is still recorded — see the module docstring.
    """

    def __init__(
        self,
        *,
        repository: EvalRunRepository,
        llm_client: LlmClient | None = None,
        default_model: str = "audit-primary",
        provider: str | None = None,
    ) -> None:
        self._repository = repository
        self._llm = llm_client
        self._model = default_model
        # The prompt-adapter family the judge prompt is rendered for (``None`` = flat).
        self._provider = provider

    async def _judge_score(self, case: EvalCase) -> float | None:
        """The LLM-as-judge score for one case, or ``None`` when no judge is available.

        The judge sees the answer and its passages and scores whether the answer is actually
        supported by them — the same 0.0–1.0 judge the Evaluation node runs over a gathered
        narrative, pointed at a single supplied case instead. Returns ``None`` (and logs) when
        no client is injected or the provider is not configured; any other failure propagates.
        """
        if self._llm is None:
            return None
        passages = (
            "\n\n".join(f"[chunk:{c.chunk_id}] {c.text}" for c in case.passages)
            if case.passages
            else "No passages were supplied for this case."
        )
        # The judge prompt is the portable skeleton rendered for this model's provider
        # family — the same behaviour under Sonnet, Gemini or GPT-6, not a per-vendor
        # re-authoring. The model is asked for strict JSON; the score is only accepted
        # after server-side validation (``parse_judge_response``) — never trusted raw.
        rendered = render_portable(EVAL_JUDGE_PROMPT, self._provider)
        messages = [PromptMessage(role="system", content=rendered.system)]
        if rendered.developer is not None:
            messages.insert(0, PromptMessage(role="developer", content=rendered.developer))
        messages.append(
            PromptMessage(
                role="user",
                content=f"Answer:\n{case.answer}\n\nPassages:\n{passages}",
            )
        )
        try:
            response = await self._llm.complete(
                messages=messages,
                model=self._model,
            )
        except LlmProviderNotConfiguredError:
            logger.warning("eval_judge_unavailable", reason="llm_provider_not_configured")
            return None
        except (KillSwitchActiveError, GuardrailViolationError) as exc:
            # A halted or guardrail-blocked judge degrades the same way an
            # unconfigured one does: the run still completes with
            # ``judge_available: false`` — evaluation must never fail because
            # a safety gate did its job.
            logger.warning("eval_judge_unavailable", reason=type(exc).__name__)
            return None
        score, errors = parse_judge_response(response.text)
        if errors:
            # A judge that cannot produce a valid score is unavailable, not a 0.0:
            # 0.0 means "unsupported", and an unparseable response is not evidence of
            # that — the run still completes with ``judge_available: false``.
            logger.warning("eval_judge_invalid", errors=errors)
            return None
        return score

    async def run_evals(
        self,
        *,
        engagement_id: str,
        cases: list[EvalCase],
        created_by: str | None,
        model_alias: str | None = None,
    ) -> EvalRun:
        """Evaluates every case (citation hygiene, plus the judge when available) and persists
        the run complete — ``status`` is always ``"completed"``: evaluation is synchronous, so a
        run is never left half-finished, and a failure raises instead of persisting a partial
        run."""
        results: list[EvalCaseResult] = []
        judge_ran = False
        for index, case in enumerate(cases):
            citation = evaluate_citations(case.answer, case.passages)
            judge_score = await self._judge_score(case)
            if judge_score is not None:
                judge_ran = True
            results.append(
                EvalCaseResult(
                    case_index=index,
                    passed=citation.passed,
                    coverage=citation.coverage,
                    unknown_citations=citation.unknown_citations,
                    unused_passages=citation.unused_chunk_ids,
                    judge_score=judge_score,
                )
            )
        mean_coverage = sum(r.coverage for r in results) / len(results) if results else 0.0
        aggregate: dict[str, Any] = {
            "mean_coverage": mean_coverage,
            "unknown_citation_count": sum(len(r.unknown_citations) for r in results),
            "judge_available": judge_ran,
            "model_alias": model_alias,
            "cases": [r.to_dict() for r in results],
        }
        return await self._repository.create(
            EvalRun(
                id="",
                engagement_id=engagement_id,
                status="completed",
                case_count=len(cases),
                pass_count=sum(1 for r in results if r.passed),
                aggregate=aggregate,
                created_by=created_by,
                model_alias=model_alias,
            )
        )

    async def list_runs(self, engagement_id: str) -> list[EvalRun]:
        return await self._repository.list_for_engagement(engagement_id)

    async def get_run(self, run_id: str) -> EvalRun | None:
        return await self._repository.get_by_id(run_id)


def _mean_or_none(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _metric_values(runs: list[EvalRun], key: str) -> list[float]:
    """The numeric values of one aggregate metric across runs that measured it."""
    values: list[float] = []
    for run in runs:
        measured = run.aggregate.get(key)
        if isinstance(measured, int | float):
            values.append(float(measured))
    return values


def summarize_eval_runs_by_model(runs: list[EvalRun]) -> list[dict[str, Any]]:
    """Per-model evaluation reporting over persisted eval runs — the A/B comparison surface.

    Groups runs by the model alias they measured (``"unlabelled"`` for runs recorded before
    Wave 1). Each row aggregates the run-level numbers the standing and retrieval evals
    record: pass rate, mean citation precision/recall and abstention rate (standing runs
    only), mean cost per task, and latency (mean of the runs' p50s, max of their p95s). A
    metric is ``None`` when no run in the group measured it — an unmeasured metric is
    unknown, never zero. Pure: no I/O, unit-tested directly.
    """
    by_model: dict[str, list[EvalRun]] = {}
    for run in runs:
        by_model.setdefault(run.model_alias or "unlabelled", []).append(run)
    summaries: list[dict[str, Any]] = []
    for model_alias in sorted(by_model):
        group = by_model[model_alias]
        case_count = sum(r.case_count for r in group)
        pass_count = sum(r.pass_count for r in group)
        p95s = _metric_values(group, "latency_p95_ms")
        last_run_at = max((r.created_at for r in group if r.created_at is not None), default=None)
        summaries.append(
            {
                "model_alias": model_alias,
                "run_count": len(group),
                "case_count": case_count,
                "pass_count": pass_count,
                "pass_rate": (pass_count / case_count) if case_count else None,
                "citation_precision": _mean_or_none(_metric_values(group, "citation_precision")),
                "citation_recall": _mean_or_none(_metric_values(group, "citation_recall")),
                "abstention_rate": _mean_or_none(_metric_values(group, "abstention_rate")),
                "mean_citation_coverage": _mean_or_none(_metric_values(group, "mean_coverage")),
                "mean_cost_per_task_usd": _mean_or_none(_metric_values(group, "cost_per_task_usd")),
                "latency_p50_ms": _mean_or_none(_metric_values(group, "latency_p50_ms")),
                "latency_p95_ms": max(p95s) if p95s else None,
                "last_run_at": last_run_at.isoformat() if last_run_at is not None else None,
            }
        )
    return summaries
