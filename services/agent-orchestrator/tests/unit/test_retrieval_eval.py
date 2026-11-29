"""Unit tests for the retrieval eval harness (``application/retrieval_eval.py``).

Fixed fixtures, no model call: a grounded answer citing real passages passes, a
fabricated citation fails on resolution, and a mostly-uncited answer fails on
coverage. These are the harness's own tests — they do not grade a live model, they
verify the checker itself against answers whose correct verdict is known in advance.
"""

from __future__ import annotations

from agent_orchestrator.application.retrieval_eval import evaluate_citations
from agent_orchestrator.domain.entities import RetrievedChunk


def _chunk(chunk_id: str, text: str) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=chunk_id, document_id="d1", text=text, rank=1)


PASSAGES = (
    _chunk("c1", "The invoice was duplicated and paid twice."),
    _chunk("c2", "Acme's payment of $5,000 was approved on 2026-01-01."),
)


def test_grounded_answer_citing_all_passages_passes() -> None:
    answer = (
        "The invoice was duplicated and paid twice [chunk:c1]. "
        "Acme's payment of $5,000 was approved on 2026-01-01 [chunk:c2]."
    )

    result = evaluate_citations(answer, PASSAGES)

    assert result.passed
    assert result.all_citations_resolve
    assert result.cited_chunk_ids == ("c1", "c2")
    assert result.unknown_citations == ()
    assert result.unused_chunk_ids == ()
    assert result.coverage == 1.0
    assert result.total_sentences == 2


def test_fabricated_citation_fails_on_resolution() -> None:
    answer = "The invoice was duplicated [chunk:c1]. The CFO approved it [chunk:made-up]."

    result = evaluate_citations(answer, PASSAGES)

    assert not result.passed
    assert not result.all_citations_resolve
    assert result.unknown_citations == ("made-up",)
    assert result.cited_chunk_ids == ("c1", "made-up")


def test_uncited_answer_fails_on_coverage_even_with_nothing_unresolvable() -> None:
    answer = "The invoice was duplicated. Acme paid $5,000. Nothing was approved."

    result = evaluate_citations(answer, PASSAGES)

    assert not result.passed
    assert result.all_citations_resolve  # no citations at all, so none are wrong
    assert result.coverage == 0.0
    assert result.unused_chunk_ids == ("c1", "c2")


def test_partially_cited_answer_reports_coverage_and_unused_passages() -> None:
    answer = "The invoice was duplicated [chunk:c1]. Acme paid $5,000. Nothing was approved."

    result = evaluate_citations(answer, PASSAGES)

    assert result.total_sentences == 3
    assert result.cited_sentences == 1
    assert result.coverage == 1 / 3
    assert result.unused_chunk_ids == ("c2",)
    assert not result.passed  # 1/3 coverage is below the 0.5 default


def test_empty_answer_never_passes() -> None:
    result = evaluate_citations("", PASSAGES)

    assert not result.passed
    assert result.total_sentences == 0
    assert result.coverage == 0.0


def test_minimum_coverage_threshold_is_honoured() -> None:
    answer = "The invoice was duplicated [chunk:c1]. Acme paid $5,000."

    assert evaluate_citations(answer, PASSAGES).passed  # 1/2 meets the 0.5 default
    assert not evaluate_citations(answer, PASSAGES, minimum_coverage=0.9).passed


def test_invalid_coverage_threshold_raises() -> None:
    import pytest

    with pytest.raises(ValueError, match="minimum_coverage"):
        evaluate_citations("Text. [chunk:c1]", PASSAGES, minimum_coverage=1.5)
