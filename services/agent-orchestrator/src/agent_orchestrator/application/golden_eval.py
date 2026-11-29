"""Golden RAG eval set — a fixed regression gate over citation hygiene.

Loads ``tests/eval/golden_cases.json`` (hand-written cases whose correct verdict
is known in advance) and runs each through
:func:`application.retrieval_eval.evaluate_citations`, the same checker the
persisted eval runs use. The gate is deliberately *deterministic*: no model call,
no live retrieval, no network — a future change to retrieval, chunking, or the
citation format that breaks citation hygiene fails ``pytest tests/unit`` in CI
instead of silently degrading answer quality.

Each case states its ``expected_passed`` verdict in the JSON, so the gate asserts
on the *verdict*, not on a score threshold that could drift: a case the authors
expect to pass must pass, and a case they expect to fail (fabricated citation,
uncited answer, empty answer, below-threshold coverage) must fail. If a case's
expected verdict ever looks wrong, the fix is to change the JSON *and* say why —
never to loosen the runner to make a red case green.

Scope, stated plainly: this gates citation *hygiene* (citations resolve, enough
sentences are cited), not semantic faithfulness — a cited sentence may still
misstate its passage. The LLM-as-judge evaluator remains the semantic check.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from agent_orchestrator.application.retrieval_eval import (
    CitationEvaluation,
    evaluate_citations,
)
from agent_orchestrator.domain.entities import RetrievedChunk

DEFAULT_GOLDEN_CASES_PATH = (
    Path(__file__).resolve().parents[3] / "tests" / "eval" / "golden_cases.json"
)


@dataclass(frozen=True)
class GoldenCase:
    """One golden case, as written in the JSON file."""

    case_id: str
    description: str
    answer: str
    passages: tuple[RetrievedChunk, ...]
    expected_passed: bool
    minimum_coverage: float = 0.5


@dataclass(frozen=True)
class GoldenCaseResult:
    """The runner's verdict for one golden case."""

    case_id: str
    expected_passed: bool
    actual_passed: bool
    evaluation: CitationEvaluation

    @property
    def matches_expected(self) -> bool:
        return self.expected_passed == self.actual_passed


@dataclass(frozen=True)
class GoldenEvalReport:
    """Aggregate over the whole golden set."""

    total: int
    matched: int
    results: tuple[GoldenCaseResult, ...]

    @property
    def mismatched(self) -> int:
        return self.total - self.matched

    @property
    def all_match(self) -> bool:
        """True only when every case's actual verdict equals its expected verdict."""
        return self.matched == self.total

    def mismatched_case_ids(self) -> tuple[str, ...]:
        return tuple(r.case_id for r in self.results if not r.matches_expected)


def _parse_case(raw: dict[str, object], *, index: int) -> GoldenCase:
    raw_id = raw.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError(f"Golden case at index {index} has no non-empty string 'id'.")
    case_id = raw_id
    raw_answer = raw.get("answer")
    if not isinstance(raw_answer, str):
        raise ValueError(f"Golden case {case_id!r} has no string 'answer'.")
    raw_expected = raw.get("expected_passed")
    if not isinstance(raw_expected, bool):
        raise ValueError(
            f"Golden case {case_id!r} has no boolean 'expected_passed'."
        )
    raw_passages = raw.get("passages")
    if not isinstance(raw_passages, list):
        raise ValueError(f"Golden case {case_id!r} has no list 'passages'.")
    passages: list[RetrievedChunk] = []
    for passage_index, raw_passage in enumerate(raw_passages):
        if not isinstance(raw_passage, dict):
            raise ValueError(
                f"Golden case {case_id!r} passage {passage_index} is not an object."
            )
        chunk_id = raw_passage.get("chunk_id")
        text = raw_passage.get("text")
        if not isinstance(chunk_id, str) or not chunk_id.strip():
            raise ValueError(
                f"Golden case {case_id!r} passage {passage_index} has no "
                "non-empty string 'chunk_id'."
            )
        if not isinstance(text, str):
            raise ValueError(
                f"Golden case {case_id!r} passage {passage_index} has no string 'text'."
            )
        document_id = raw_passage.get("document_id")
        passages.append(
            RetrievedChunk(
                chunk_id=chunk_id,
                document_id=document_id if isinstance(document_id, str) else "golden",
                text=text,
                rank=1,
            )
        )
    minimum_coverage = raw.get("minimum_coverage", 0.5)
    if not isinstance(minimum_coverage, int | float) or not 0.0 <= minimum_coverage <= 1.0:
        raise ValueError(
            f"Golden case {case_id!r} 'minimum_coverage' must be a number in [0, 1]."
        )
    description = raw.get("description")
    return GoldenCase(
        case_id=case_id,
        description=description if isinstance(description, str) else "",
        answer=raw_answer,
        passages=tuple(passages),
        expected_passed=raw_expected,
        minimum_coverage=float(minimum_coverage),
    )


def load_golden_cases(path: str | Path = DEFAULT_GOLDEN_CASES_PATH) -> list[GoldenCase]:
    """Loads and validates the golden cases from ``path`` (JSON list of case objects).

    Raises ``FileNotFoundError`` for a missing file and ``ValueError`` for malformed
    JSON or a case missing a required field — a broken golden set must fail loudly,
    never silently evaluate zero cases and report a pass.
    """
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Golden cases file {path} must contain a JSON list.")
    if not data:
        raise ValueError(f"Golden cases file {path} contains no cases.")
    seen: set[str] = set()
    cases: list[GoldenCase] = []
    for index, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise ValueError(f"Golden case at index {index} is not a JSON object.")
        case = _parse_case(raw, index=index)
        if case.case_id in seen:
            raise ValueError(f"Duplicate golden case id {case.case_id!r}.")
        seen.add(case.case_id)
        cases.append(case)
    return cases


def run_golden_eval(
    path: str | Path = DEFAULT_GOLDEN_CASES_PATH,
) -> GoldenEvalReport:
    """Runs every golden case through ``evaluate_citations`` and returns the aggregate.

    A case "matches" when its actual ``passed`` verdict equals its expected one —
    so an expected-fail case that fails counts as a match, and an expected-pass
    case that fails (or an expected-fail case that passes) counts as a mismatch.
    """
    cases = load_golden_cases(path)
    results: list[GoldenCaseResult] = []
    for case in cases:
        evaluation = evaluate_citations(
            case.answer, list(case.passages), minimum_coverage=case.minimum_coverage
        )
        results.append(
            GoldenCaseResult(
                case_id=case.case_id,
                expected_passed=case.expected_passed,
                actual_passed=evaluation.passed,
                evaluation=evaluation,
            )
        )
    matched = sum(1 for r in results if r.matches_expected)
    return GoldenEvalReport(total=len(results), matched=matched, results=tuple(results))
