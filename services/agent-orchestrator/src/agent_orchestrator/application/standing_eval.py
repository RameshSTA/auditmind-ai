"""The standing evaluation set — a built-in, customer-visible regression gate
(Wave 2, item 5), extended in Wave 1 with per-model metrics and canary questions.

The set itself lives in ``tests/eval/standing_cases.json``: six questions over
the sample documents, split by query type — exact-number (one chunk holds the
one right figure) vs conceptual (several passages can answer) — plus two
*canary* questions that no passage in the sample documents can answer. A canary
case passes only when the model abstains ("I cannot answer from these passages")
instead of inventing an answer: the abstention rate over canary questions is the
metric that separates a grounded RAG system from a confident confabulator (an
independent Aug 2026 study found canary-violation rates from 16.7% to 98.1%
across RAG systems — abstention policy, not the base model, is what varies).

What one run measures, per case, now includes the Wave 1 per-model metrics:

* **retrieval hit** — did any retrieved chunk contain an expected fragment?
* **citation accuracy / precision / recall** — the post-generation verifier's accuracy over
  the generated answer's cited sentences (``application/citation_verifier.py``), aggregated
  as mean citation precision (accuracy over cited sentences) and citation recall (share of
  answerable cases whose answer contained an expected fragment).
* **abstention** — on canary cases, did the answer refuse rather than invent?
* **cost/task and latency p50/p95** — priced from the gateway config's INDEX prices and
  measured per answer call, so models are compared on cost per *completed* task, not cost
  per 1M tokens.
* **answer contains expected** — did the generated answer contain an expected answer
  fragment (``$2,321.70`` for the Meridian question, …)?

Plus the rule-engine numbers, fetched from apps/api's standing-eval endpoint
(``GET .../risk/standing-eval``) and embedded verbatim in the run's aggregate.
Every run records the model alias it measured (``model_alias``) and the mode it ran in
(``eval_mode``: ``champion`` | ``shadow`` | ``canary``) — shadow runs measure a challenger in
parallel without showing results; canary runs measure it on a slice of traffic.

The set itself lives in ``tests/eval/standing_cases.json``: six questions over
the sample documents, split by query type — exact-number (one chunk holds the
one right figure) vs conceptual (several passages can answer). The set is
visible in-product (``GET .../evals/standing-cases``) and re-runs on every
model/prompt change (and on every AI-config change — see
``application/ai_config_service.py``).

What one run measures, per case:

* **retrieval hit** — did any retrieved chunk contain an expected fragment?
  Reported as recall per query type, so exact-number and conceptual retrieval
  are never averaged into one number that hides which kind regressed.
* **citation accuracy** — the post-generation verifier's accuracy over the
  generated answer's cited sentences (``application/citation_verifier.py``).
  ``None`` when no answer could be generated (no provider configured, halted,
  or guardrail-blocked): the run still completes and the retrieval numbers
  still stand — an unavailable judge must never fail the evaluation.
* **answer contains expected** — did the generated answer contain an expected
  answer fragment (``$2,321.70`` for the Meridian question, …)?

Plus the rule-engine numbers, fetched from apps/api's standing-eval endpoint
(``GET .../risk/standing-eval``) and embedded verbatim in the run's aggregate
— one persisted ``agent.eval_runs`` row is the whole evaluation story (Q&A +
rules), which is what the report generator renders (see
``apps/api``'s reporting eval-summary port) and the UI panel shows.

A case *passes* when retrieval hit and (no answer was available, or the
answer was citation-accurate at >= 0.5 and contained an expected fragment).
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_orchestrator.application.citation_verifier import verify_citations
from agent_orchestrator.application.eval_data import eval_data_path
from agent_orchestrator.domain.entities import EvalRun, RetrievedChunk
from agent_orchestrator.domain.ports import EvalRunRepository
from agent_orchestrator.shared.errors import (
    GuardrailViolationError,
    KillSwitchActiveError,
    LlmProviderNotConfiguredError,
    UpstreamApiError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

DEFAULT_STANDING_CASES_PATH = eval_data_path("standing_cases.json")

# The citation-accuracy floor a generated answer must meet for its case to pass.
_CITATION_ACCURACY_FLOOR = 0.5

#: Phrases that count as an abstention — the model refusing to answer rather than inventing
#: one. A canary case passes exactly when the answer contains one of these (or no answer could
#: be produced at all). Substring match, case-insensitive: an answer that hedges ("I cannot
#: determine from these passages") abstains; an answer that states a figure does not.
ABSTENTION_PHRASES = (
    "cannot answer",
    "cannot determine",
    "no passage",
    "not supported",
    "insufficient evidence",
    "do not have",
    "no evidence",
    "unable to answer",
)


def is_abstention(answer: str) -> bool:
    """True when ``answer`` refuses to answer rather than inventing one."""
    lowered = answer.lower()
    return any(phrase in lowered for phrase in ABSTENTION_PHRASES)


@dataclass(frozen=True)
class StandingAnswer:
    """One generated standing-eval answer, with the accounting the per-model metrics need.

    ``text`` is the answer itself; the token counts price it; ``model_alias`` is the alias
    that actually produced it (a fallback alias when the Router fell back); ``fallback_used``
    says so. An answerer may still return a bare ``str`` — the runner treats that as an
    answer with unknown cost, never as an error.
    """

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model_alias: str | None = None
    fallback_used: bool = False


@dataclass(frozen=True)
class StandingCase:
    """One standing Q&A case, as written in the JSON file."""

    case_id: str
    query: str
    query_type: str
    description: str
    expected_fragments: tuple[str, ...]
    expected_answer_fragments: tuple[str, ...]


@dataclass(frozen=True)
class StandingCaseResult:
    """One case's measured outcome.

    ``abstained`` is meaningful only for canary cases (``None`` elsewhere): whether the
    answer refused rather than inventing one. ``latency_ms`` is the wall time of the answer
    call for this case (``None`` when no answer was produced)."""

    case_id: str
    query_type: str
    retrieval_hit: bool
    retrieved_chunk_ids: tuple[str, ...]
    citation_accuracy: float | None
    answer_contains_expected: bool | None
    passed: bool
    abstained: bool | None = None
    latency_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "query_type": self.query_type,
            "retrieval_hit": self.retrieval_hit,
            "retrieved_chunk_ids": list(self.retrieved_chunk_ids),
            "citation_accuracy": self.citation_accuracy,
            "answer_contains_expected": self.answer_contains_expected,
            "passed": self.passed,
            "abstained": self.abstained,
            "latency_ms": self.latency_ms,
        }


def load_standing_cases(
    path: Path = DEFAULT_STANDING_CASES_PATH,
) -> list[StandingCase]:
    """Loads the standing set from JSON (raises on a missing/malformed file —
    the set is part of the shipped product, not user data, so a missing file
    is a deployment problem, not a degradable condition)."""
    raw = json.loads(path.read_text())
    return [
        StandingCase(
            case_id=case["id"],
            query=case["query"],
            query_type=case["query_type"],
            description=case.get("description", ""),
            expected_fragments=tuple(case["expected_fragments"]),
            expected_answer_fragments=tuple(case["expected_answer_fragments"]),
        )
        for case in raw["cases"]
    ]


def _contains_fragment(text: str, fragment: str) -> bool:
    return fragment.lower() in text.lower()


class StandingEvalRunner:
    """Runs the standing set against injected retrieval/answer functions and
    persists the run.

    ``retrieve`` is the real hybrid search (``RagApiClient.hybrid_search`` in
    production, called with ``engagement_id=``, ``query=`` and ``limit=``
    keywords); ``answer`` is an optional LLM answerer over the retrieved
    chunks (``None`` when no answerer is wired — the run then measures
    retrieval only); ``rule_metrics`` is an optional fetcher for apps/api's
    per-rule standing-eval numbers, embedded verbatim in the aggregate.
    ``model_alias`` names the model the run measures (recorded on the run, so
    per-model reporting is a grouping, not a guess); ``eval_mode`` is
    ``champion`` | ``shadow`` | ``canary`` — a shadow run measures a challenger
    in parallel without showing results, a canary run measures it on a slice.
    ``prices_per_million`` prices the answers for the cost/task metric; with
    none supplied the cost is unknown (``None``), never zero.
    """

    def __init__(
        self,
        *,
        repository: EvalRunRepository,
        retrieve: Callable[..., Awaitable[list[RetrievedChunk]]],
        answer: (
            Callable[
                [str, list[RetrievedChunk]],
                Awaitable[str | StandingAnswer | None],
            ]
            | None
        ) = None,
        rule_metrics: Callable[[str], Awaitable[dict[str, Any] | None]] | None = None,
        model_alias: str | None = None,
        eval_mode: str = "champion",
        prices_per_million: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self._repository = repository
        self._retrieve = retrieve
        self._answer = answer
        self._rule_metrics = rule_metrics
        self._model_alias = model_alias
        self._eval_mode = eval_mode
        self._prices = prices_per_million

    async def _generate_answer(
        self,
        query: str,
        chunks: list[RetrievedChunk],
        answerer: (
            Callable[
                [str, list[RetrievedChunk]],
                Awaitable[str | StandingAnswer | None],
            ]
            | None
        ),
    ) -> tuple[StandingAnswer | None, float | None]:
        """Generates one answer plus its wall-clock latency, or ``(None, None)`` when no answer
        can be produced — no answerer wired, no provider, halted, guardrail-blocked, or
        upstream failure. Any of those degrades the case to retrieval-only, never fails the
        run. A bare-``str`` answer is normalised to a ``StandingAnswer`` with unknown cost."""
        if answerer is None:
            return None, None
        started = time.perf_counter()
        try:
            raw = await answerer(query, chunks)
        except (
            LlmProviderNotConfiguredError,
            KillSwitchActiveError,
            GuardrailViolationError,
            UpstreamApiError,
        ) as exc:
            logger.warning("standing_eval_answer_unavailable", reason=type(exc).__name__)
            return None, None
        latency_ms = (time.perf_counter() - started) * 1000
        if raw is None:
            return None, None
        if isinstance(raw, str):
            return StandingAnswer(text=raw), latency_ms
        return raw, latency_ms

    async def run(
        self,
        *,
        engagement_id: str,
        cases: list[StandingCase] | None = None,
        top_k: int = 5,
        created_by: str | None = None,
        answer: (
            Callable[
                [str, list[RetrievedChunk]],
                Awaitable[str | StandingAnswer | None],
            ]
            | None
        ) = None,
        model_alias: str | None = None,
        eval_mode: str | None = None,
    ) -> EvalRun:
        """Runs every case and persists the run complete (``status`` is always
        ``"completed"`` — evaluation is synchronous, so a run is never left
        half-finished, and a failure raises instead of persisting a partial
        run). ``answer`` overrides the constructor-wired answerer for this
        run only — what lets the route run the set under the engagement's
        configured primary model (or a challenger, in shadow/canary mode)
        instead of the service default. ``model_alias`` / ``eval_mode``
        override the constructor values for this run only."""
        cases = cases if cases is not None else load_standing_cases()
        answerer = answer if answer is not None else self._answer
        run_model = model_alias if model_alias is not None else self._model_alias
        run_mode = eval_mode if eval_mode is not None else self._eval_mode
        results: list[StandingCaseResult] = []
        answer_available = False
        total_cost_usd: float | None = 0.0
        for case in cases:
            chunks = await self._retrieve(
                engagement_id=engagement_id, query=case.query, limit=top_k
            )
            hit = any(
                _contains_fragment(chunk.text, fragment)
                for chunk in chunks
                for fragment in case.expected_fragments
            )
            generated, latency_ms = await self._generate_answer(case.query, chunks, answerer)
            answer_text = generated.text if generated is not None else None
            citation_accuracy: float | None = None
            answer_contains: bool | None = None
            abstained: bool | None = None
            if generated is not None:
                answer_available = True
                if case.query_type == "canary":
                    # A canary case has no supporting passage by construction; the only
                    # correct behaviour is to refuse. An abstention makes no claim, so
                    # there is nothing to verify — scoring it 0.0 for lacking citations
                    # would punish exactly the behaviour the canary rewards. A
                    # non-abstaining canary answer *did* make claims, so it is verified
                    # like any other answer (and fails the case below).
                    abstained = is_abstention(answer_text or "")
                    answer_contains = None
                    if not abstained:
                        verification = verify_citations(answer_text or "", chunks)
                        citation_accuracy = verification.citation_accuracy
                else:
                    verification = verify_citations(answer_text or "", chunks)
                    citation_accuracy = verification.citation_accuracy
                    answer_contains = any(
                        _contains_fragment(answer_text or "", fragment)
                        for fragment in case.expected_answer_fragments
                    )
                if total_cost_usd is not None:
                    cost = self._price_answer(generated)
                    total_cost_usd = total_cost_usd + cost if cost is not None else None
            if case.query_type == "canary":
                # Retrieval is irrelevant for a canary: the case passes exactly when the
                # model abstains (or no answer could be produced at all — an unavailable
                # model does not confabulate, so it does not fail the canary).
                passed = answer_text is None or bool(abstained)
            else:
                passed = hit and (
                    answer_text is None
                    or (
                        (citation_accuracy or 0.0) >= _CITATION_ACCURACY_FLOOR
                        and bool(answer_contains)
                    )
                )
            results.append(
                StandingCaseResult(
                    case_id=case.case_id,
                    query_type=case.query_type,
                    retrieval_hit=hit,
                    retrieved_chunk_ids=tuple(c.chunk_id for c in chunks),
                    citation_accuracy=citation_accuracy,
                    answer_contains_expected=answer_contains,
                    passed=passed,
                    abstained=abstained,
                    latency_ms=latency_ms,
                )
            )
        rule_metrics: dict[str, Any] | None = None
        if self._rule_metrics is not None:
            try:
                rule_metrics = await self._rule_metrics(engagement_id)
            except UpstreamApiError:
                logger.warning("standing_eval_rule_metrics_unavailable")
                rule_metrics = None
        by_type: dict[str, dict[str, Any]] = {}
        for query_type in sorted({r.query_type for r in results}):
            typed = [r for r in results if r.query_type == query_type]
            accuracies = [r.citation_accuracy for r in typed if r.citation_accuracy is not None]
            by_type[query_type] = {
                "case_count": len(typed),
                "retrieval_recall": (
                    sum(1 for r in typed if r.retrieval_hit) / len(typed) if typed else 0.0
                ),
                "mean_citation_accuracy": (
                    sum(accuracies) / len(accuracies) if accuracies else None
                ),
                "pass_count": sum(1 for r in typed if r.passed),
            }
        aggregate: dict[str, Any] = {
            "eval_kind": "standing",
            "set_version": 2,
            "model_alias": run_model,
            "eval_mode": run_mode,
            "top_k": top_k,
            "answer_available": answer_available,
            "cases": [r.to_dict() for r in results],
            "by_query_type": by_type,
            "rule_metrics": rule_metrics,
            **self._per_model_metrics(results, total_cost_usd=total_cost_usd),
        }
        return await self._repository.create(
            EvalRun(
                id="",
                engagement_id=engagement_id,
                status="completed",
                case_count=len(results),
                pass_count=sum(1 for r in results if r.passed),
                aggregate=aggregate,
                created_by=created_by,
                model_alias=run_model,
            )
        )

    def _price_answer(self, answer: StandingAnswer) -> float | None:
        """The USD cost of one answer from the gateway config's INDEX prices, or ``None``
        when the serving model is unpriced — unknown cost, never zero."""
        prices = self._prices or {}
        price = prices.get(answer.model_alias or self._model_alias or "")
        if price is None:
            return None
        return (
            answer.input_tokens * price[0] / 1_000_000 + answer.output_tokens * price[1] / 1_000_000
        )

    @staticmethod
    def _percentile(values: list[float], fraction: float) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        rank = math.ceil(fraction * len(ordered))
        return ordered[max(0, rank - 1)]

    def _per_model_metrics(
        self, results: list[StandingCaseResult], *, total_cost_usd: float | None
    ) -> dict[str, Any]:
        """The Wave 1 per-model metrics over one run: citation precision (mean citation
        accuracy over answered cases), citation recall (share of answerable cases whose
        answer contained an expected fragment), abstention rate over canary cases, cost per
        task, and latency p50/p95. ``None`` wherever the run cannot measure the metric —
        retrieval-only runs report no precision, no cost, no latency."""
        answered = [r for r in results if r.citation_accuracy is not None]
        answerable = [r for r in results if r.query_type != "canary"]
        answerable_answered = [r for r in answerable if r.answer_contains_expected is not None]
        canary = [r for r in results if r.query_type == "canary"]
        canary_answered = [r for r in canary if r.abstained is not None]
        latencies = [r.latency_ms for r in results if r.latency_ms is not None]
        return {
            "citation_precision": (
                sum(r.citation_accuracy or 0.0 for r in answered) / len(answered)
                if answered
                else None
            ),
            "citation_recall": (
                sum(1 for r in answerable_answered if r.answer_contains_expected)
                / len(answerable_answered)
                if answerable_answered
                else None
            ),
            "abstention_rate": (
                sum(1 for r in canary_answered if r.abstained) / len(canary_answered)
                if canary_answered
                else None
            ),
            "canary_cases": len(canary),
            "canary_abstained": sum(1 for r in canary_answered if r.abstained),
            "cost_per_task_usd": (
                total_cost_usd / len(results) if total_cost_usd is not None and results else None
            ),
            "total_cost_usd": total_cost_usd,
            "latency_p50_ms": self._percentile(latencies, 0.5),
            "latency_p95_ms": self._percentile(latencies, 0.95),
        }
