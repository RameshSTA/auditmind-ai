"""Golden RAG eval — the fixed regression gate over citation hygiene.

Runs the hand-written cases in ``tests/eval/golden_cases.json`` through
``application/golden_eval.run_golden_eval`` and asserts each case's actual verdict
matches the verdict the case's author wrote in the JSON. A future change to
retrieval, chunking, or the citation format that breaks citation hygiene fails
this test in CI (it lives in ``tests/unit``, which the
``ci-agent-orchestrator.yml`` unit-tests job runs as ``pytest tests/unit -v``)
instead of silently degrading answer quality.

The runner itself is also tested against malformed input, so a broken golden set
fails loudly rather than silently evaluating zero cases and reporting a pass.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_orchestrator.application.golden_eval import (
    DEFAULT_GOLDEN_CASES_PATH,
    load_golden_cases,
    run_golden_eval,
)

GOLDEN_CASES_PATH = Path(__file__).resolve().parents[1] / "eval" / "golden_cases.json"


def test_golden_cases_file_is_the_default_path() -> None:
    assert GOLDEN_CASES_PATH == DEFAULT_GOLDEN_CASES_PATH
    assert GOLDEN_CASES_PATH.is_file()


def test_golden_set_has_the_expected_cases() -> None:
    cases = load_golden_cases(GOLDEN_CASES_PATH)

    assert [c.case_id for c in cases] == [
        "grounded-all-cited",
        "fabricated-citation",
        "uncited-answer",
        "empty-answer",
        "partially-cited",
        "unused-passage",
        "coverage-boundary",
        "single-sentence-cited",
    ]
    assert [c.expected_passed for c in cases] == [
        True,
        False,
        False,
        False,
        False,
        True,
        True,
        True,
    ]


def test_golden_eval_every_case_matches_its_expected_verdict() -> None:
    report = run_golden_eval(GOLDEN_CASES_PATH)

    assert report.total == 8
    assert report.matched == 8
    assert report.all_match
    assert report.mismatched_case_ids() == ()


def test_golden_eval_per_case_verdicts() -> None:
    report = run_golden_eval(GOLDEN_CASES_PATH)
    by_id = {result.case_id: result for result in report.results}

    assert by_id["grounded-all-cited"].actual_passed is True
    assert by_id["fabricated-citation"].actual_passed is False
    assert by_id["fabricated-citation"].evaluation.unknown_citations == ("made-up",)
    assert by_id["uncited-answer"].actual_passed is False
    assert by_id["uncited-answer"].evaluation.coverage == 0.0
    assert by_id["empty-answer"].actual_passed is False
    assert by_id["empty-answer"].evaluation.total_sentences == 0
    assert by_id["partially-cited"].actual_passed is False
    assert by_id["partially-cited"].evaluation.coverage == pytest.approx(1 / 3)
    # Unused passages are a tuning signal, not a failure.
    assert by_id["unused-passage"].actual_passed is True
    assert by_id["unused-passage"].evaluation.unused_chunk_ids == ("c2",)
    assert by_id["coverage-boundary"].actual_passed is True
    assert by_id["coverage-boundary"].evaluation.coverage == pytest.approx(0.5)
    assert by_id["single-sentence-cited"].actual_passed is True


def test_load_golden_cases_rejects_a_missing_file() -> None:
    with pytest.raises(FileNotFoundError):
        load_golden_cases(GOLDEN_CASES_PATH.parent / "does-not-exist.json")


def test_load_golden_cases_rejects_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "golden_cases.json"
    path.write_text(
        '[{"id": "dup", "answer": "Text [chunk:c1].", "passages": [], '
        '"expected_passed": false}, '
        '{"id": "dup", "answer": "Text [chunk:c1].", "passages": [], '
        '"expected_passed": false}]',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Duplicate golden case id"):
        load_golden_cases(path)


def test_load_golden_cases_rejects_an_empty_set(tmp_path: Path) -> None:
    path = tmp_path / "golden_cases.json"
    path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="no cases"):
        load_golden_cases(path)


def test_load_golden_cases_rejects_a_case_without_an_expected_verdict(tmp_path: Path) -> None:
    path = tmp_path / "golden_cases.json"
    path.write_text(
        '[{"id": "no-verdict", "answer": "Text [chunk:c1].", "passages": []}]',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="expected_passed"):
        load_golden_cases(path)
