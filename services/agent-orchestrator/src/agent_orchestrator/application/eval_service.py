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

from agent_orchestrator.application.nodes import (
    _EVALUATION_SYSTEM_PROMPT,
    _parse_evaluation_score,
)
from agent_orchestrator.application.retrieval_eval import evaluate_citations
from agent_orchestrator.domain.entities import EvalRun, PromptMessage, RetrievedChunk
from agent_orchestrator.domain.ports import EvalRunRepository, LlmClient
from agent_orchestrator.shared.errors import LlmProviderNotConfiguredError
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
        default_model: str = "primary-model",
    ) -> None:
        self._repository = repository
        self._llm = llm_client
        self._model = default_model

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
        try:
            response = await self._llm.complete(
                messages=[
                    PromptMessage(role="system", content=_EVALUATION_SYSTEM_PROMPT),
                    PromptMessage(
                        role="user",
                        content=f"Answer:\n{case.answer}\n\nPassages:\n{passages}",
                    ),
                ],
                model=self._model,
            )
        except LlmProviderNotConfiguredError:
            logger.warning("eval_judge_unavailable", reason="llm_provider_not_configured")
            return None
        return _parse_evaluation_score(response.text)

    async def run_evals(
        self, *, engagement_id: str, cases: list[EvalCase], created_by: str | None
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
        mean_coverage = (
            sum(r.coverage for r in results) / len(results) if results else 0.0
        )
        aggregate: dict[str, Any] = {
            "mean_coverage": mean_coverage,
            "unknown_citation_count": sum(len(r.unknown_citations) for r in results),
            "judge_available": judge_ran,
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
            )
        )

    async def list_runs(self, engagement_id: str) -> list[EvalRun]:
        return await self._repository.list_for_engagement(engagement_id)

    async def get_run(self, run_id: str) -> EvalRun | None:
        return await self._repository.get_by_id(run_id)
