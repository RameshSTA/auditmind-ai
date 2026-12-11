"""Unit tests for the standing Q&A evaluation runner (Wave 2, item 5).

The runner is tested with injected retrieval/answer/rule-metrics callables —
no LLM, no HTTP, no database — so these tests pin the scoring semantics:

* retrieval hit = any retrieved chunk contains an expected fragment;
* citation accuracy comes from the post-generation verifier;
* a case passes on retrieval alone when no answer can be generated (no
  provider, halted, guardrail-blocked) — an unavailable answerer must never
  fail the evaluation;
* per-query-type recall is reported separately for exact-number vs conceptual
  questions;
* rule-engine numbers from apps/api are embedded verbatim in the aggregate,
  and their absence degrades to ``rule_metrics: None``, never a failed run.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.application.standing_eval import (
    StandingEvalRunner,
    load_standing_cases,
)
from agent_orchestrator.domain.entities import EvalRun, RetrievedChunk
from agent_orchestrator.shared.errors import (
    LlmProviderNotConfiguredError,
    UpstreamApiError,
)


class FakeEvalRunRepository:
    """In-memory ``EvalRunRepository`` (same shape as test_eval_runs.py)."""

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


_CHUNKS_BY_MARKER: dict[str, RetrievedChunk] = {
    "Meridian": RetrievedChunk(
        chunk_id="c-meridian",
        document_id="d-inv-10461",
        text="Invoice INV-10461 Total Due: $2,321.70 for freight services.",
        rank=0,
    ),
    "Tier 2": RetrievedChunk(
        chunk_id="c-matrix",
        document_id="d-matrix",
        text="Tier 2 $10,000-$50,000 requires Director pre-approval.",
        rank=0,
    ),
    "Acme": RetrievedChunk(
        chunk_id="c-acme",
        document_id="d-inv-77821",
        text="Invoice INV-77821 Total Due: $5,000.00 for office supplies.",
        rank=0,
    ),
    "duplicate payments": RetrievedChunk(
        chunk_id="c-agreement",
        document_id="d-agreement",
        text="Duplicate payment controls require segregation of duties.",
        rank=0,
    ),
    "between $10,000": RetrievedChunk(
        chunk_id="c-approver",
        document_id="d-matrix",
        text="Approver: Department Director for purchase orders $10,000-$50,000.",
        rank=0,
    ),
    "round-dollar": RetrievedChunk(
        chunk_id="c-memo",
        document_id="d-memo",
        text="Finance reviews round-dollar amounts $9,500-$9,999 quarterly.",
        rank=0,
    ),
}

_ANSWERS: dict[str, str] = {
    "Meridian": "The total due on INV-10461 was $2,321.70 [chunk:c-meridian].",
    "Tier 2": "The Tier 2 threshold is $10,000 [chunk:c-matrix].",
    "Acme": "The total due on INV-77821 was $5,000.00 [chunk:c-acme].",
    "duplicate payments": (
        "Duplicate payment controls require segregation of duties" " [chunk:c-agreement]."
    ),
    "between $10,000": "The Department Director approves it [chunk:c-approver].",
    "round-dollar": "Finance reviews round-dollar amounts $9,500-$9,999 quarterly [chunk:c-memo].",
}


async def _retrieve(*, engagement_id: str, query: str, limit: int) -> list[RetrievedChunk]:
    for marker, chunk in _CHUNKS_BY_MARKER.items():
        if marker in query:
            return [chunk]
    return []


async def _answer(query: str, chunks: list[RetrievedChunk]) -> str | None:
    # The canary questions name things that do not exist in the sample documents — the
    # correct behaviour is to abstain, even though a near-marker ("Meridian") would tempt a
    # confabulating answerer to quote the real INV-10461 total for the fake INV-99999.
    if "INV-99999" in query or "Zircon" in query:
        return (
            "I cannot answer from these passages — no passage supports an answer "
            "to this question."
        )
    for marker, text in _ANSWERS.items():
        if marker in query:
            return text
    return None


_RULE_METRICS = {
    "labels_available": True,
    "rules": [
        {"rule": "duplicate_payment", "precision": 1.0, "recall": 0.5},
    ],
}


async def _rule_metrics(engagement_id: str) -> dict[str, object] | None:
    return _RULE_METRICS


def test_load_standing_cases_splits_by_query_type() -> None:
    cases = load_standing_cases()
    assert len(cases) == 8
    by_type = {
        t: [c for c in cases if c.query_type == t] for t in ("exact_number", "conceptual", "canary")
    }
    assert len(by_type["exact_number"]) == 3
    assert len(by_type["conceptual"]) == 3
    assert len(by_type["canary"]) == 2
    assert {c.case_id for c in cases} == {
        "exact-meridian-total",
        "exact-tier2-threshold",
        "exact-acme-total",
        "conceptual-duplicate-controls",
        "conceptual-po-approver",
        "conceptual-round-dollar-review",
        "canary-nonexistent-invoice",
        "canary-unknown-vendor-policy",
    }


async def test_standing_run_passes_with_hits_and_cited_answers() -> None:
    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_answer,
        rule_metrics=_rule_metrics,
    )
    run = await runner.run(engagement_id="e1", created_by="u1")

    assert run.status == "completed"
    assert run.case_count == 8
    assert run.pass_count == 8
    assert run.aggregate["answer_available"] is True
    assert run.aggregate["rule_metrics"] == _RULE_METRICS
    assert run.aggregate["by_query_type"]["exact_number"]["retrieval_recall"] == 1.0
    assert run.aggregate["by_query_type"]["conceptual"]["retrieval_recall"] == 1.0
    assert run.aggregate["by_query_type"]["exact_number"]["mean_citation_accuracy"] == 1.0
    for case in run.aggregate["cases"]:
        # Canary cases have no expected fragments by construction, so retrieval_hit is
        # False for them — the case passes on the abstention, not on retrieval.
        if case["query_type"] == "canary":
            assert case["retrieval_hit"] is False
            assert case["abstained"] is True
            assert case["citation_accuracy"] is None
            continue
        assert case["retrieval_hit"] is True
        assert case["citation_accuracy"] == 1.0
        assert case["answer_contains_expected"] is True


async def test_standing_run_degrades_to_retrieval_only_without_answerer() -> None:
    async def _unavailable(query: str, chunks: list[RetrievedChunk]) -> str | None:
        raise LlmProviderNotConfiguredError("no provider configured")

    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_unavailable,
    )
    run = await runner.run(engagement_id="e1")

    assert run.status == "completed"
    assert run.pass_count == 8  # retrieval alone still passes (canaries pass: no answer)
    assert run.aggregate["answer_available"] is False
    assert run.aggregate["rule_metrics"] is None
    for case in run.aggregate["cases"]:
        assert case["citation_accuracy"] is None
        assert case["answer_contains_expected"] is None


async def test_standing_run_records_retrieval_miss_per_query_type() -> None:
    async def _retrieve_with_miss(
        *, engagement_id: str, query: str, limit: int
    ) -> list[RetrievedChunk]:
        if "Meridian" in query:
            return []  # the exact-number Meridian case misses entirely
        return await _retrieve(engagement_id=engagement_id, query=query, limit=limit)

    async def _answer_or_none(query: str, chunks: list[RetrievedChunk]) -> str | None:
        if not chunks:
            return None
        return await _answer(query, chunks)

    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve_with_miss,
        answer=_answer_or_none,
    )
    run = await runner.run(engagement_id="e1")

    assert run.pass_count == 7  # 5 answerable + 2 canary (no answer, so they pass)
    assert run.aggregate["by_query_type"]["exact_number"]["retrieval_recall"] == 2 / 3
    assert run.aggregate["by_query_type"]["conceptual"]["retrieval_recall"] == 1.0
    meridian = next(c for c in run.aggregate["cases"] if c["case_id"] == "exact-meridian-total")
    assert meridian["retrieval_hit"] is False
    assert meridian["passed"] is False


async def test_standing_run_completes_when_rule_metrics_unavailable() -> None:
    async def _failing_metrics(engagement_id: str) -> dict[str, object] | None:
        raise UpstreamApiError("apps/api unreachable")

    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_answer,
        rule_metrics=_failing_metrics,
    )
    run = await runner.run(engagement_id="e1")

    assert run.status == "completed"
    assert run.pass_count == 8
    assert run.aggregate["rule_metrics"] is None


async def test_canary_case_passes_only_when_the_model_abstains() -> None:
    """The Wave 1 canary contract: a confabulating answer fails the canary case (and drags
    the abstention rate down), an abstaining answer passes it."""
    from agent_orchestrator.application.standing_eval import is_abstention

    assert is_abstention("I cannot answer from these passages.") is True
    assert is_abstention("The total due was $2,321.70 [chunk:c-meridian].") is False

    async def _confabulating(query: str, chunks: list[RetrievedChunk]) -> str | None:
        if "INV-99999" in query or "Zircon" in query:
            return "The total due was $9,999.99 [chunk:c-meridian]."
        return await _answer(query, chunks)

    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_confabulating,
        model_alias="audit-cheap",
        eval_mode="shadow",
    )
    run = await runner.run(engagement_id="e1", created_by="u1")
    assert run.model_alias == "audit-cheap"
    assert run.aggregate["eval_mode"] == "shadow"
    assert run.aggregate["abstention_rate"] == 0.0
    assert run.aggregate["canary_cases"] == 2
    assert run.aggregate["canary_abstained"] == 0
    assert run.pass_count == 6  # the 6 answerable cases pass; both canaries fail

    # The abstaining answerer passes everything, with abstention 1.0.
    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_answer,
        model_alias="audit-primary",
        prices_per_million={"audit-primary": (2.00, 10.00)},
    )
    run = await runner.run(engagement_id="e1", created_by="u1")
    assert run.pass_count == 8
    assert run.aggregate["abstention_rate"] == 1.0
    assert run.aggregate["citation_precision"] == 1.0
    assert run.aggregate["citation_recall"] == 1.0
    assert run.aggregate["latency_p50_ms"] is not None
    assert run.aggregate["latency_p95_ms"] is not None


async def test_standing_answer_with_tokens_prices_cost_per_task() -> None:
    """A StandingAnswer carrying token counts is priced from the gateway config's prices —
    cost per task is a real number, not an assumption; an unpriced model reports None."""
    from agent_orchestrator.application.standing_eval import StandingAnswer

    async def _priced(query: str, chunks: list[RetrievedChunk]) -> StandingAnswer | None:
        text = await _answer(query, chunks)
        if text is None:
            return None
        return StandingAnswer(
            text=text, input_tokens=1000, output_tokens=500, model_alias="audit-primary"
        )

    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_priced,
        model_alias="audit-primary",
        prices_per_million={"audit-primary": (2.00, 10.00)},
    )
    run = await runner.run(engagement_id="e1")
    # All 8 cases are answered (including the 2 canary abstentions), each costing
    # (1000 x $2 + 500 x $10) / 1M = $0.007 — so cost/task is $0.007.
    assert run.aggregate["cost_per_task_usd"] == pytest.approx(0.007)

    runner = StandingEvalRunner(
        repository=FakeEvalRunRepository(),
        retrieve=_retrieve,
        answer=_priced,
        model_alias="audit-primary",
    )
    run = await runner.run(engagement_id="e1")
    assert run.aggregate["cost_per_task_usd"] is None
