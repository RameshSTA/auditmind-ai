"""Regression gate for the labelled rule benchmark.

Floors sit just under today's measured numbers. A drop means a rule got worse; a rise means
update the floors (and docs/engineering/RULE_BENCHMARK.md). Known gaps are pinned too, so
fixing one shows up as a deliberate change rather than a silent one.
"""

from __future__ import annotations

from auditmind_api.risk.application.benchmark import (
    DUPLICATE,
    ROUND_DOLLAR,
    SPLIT,
    STRUCTURING,
    VENDOR_EMPLOYEE,
    generate_benchmark,
    run_benchmark,
)

_BENCH = generate_benchmark()
_RESULT = run_benchmark(_BENCH)


def _slice(rule: str, name: str) -> float:
    return next(s.rate for s in _RESULT.rules[rule].slices if s.slice_name == name)


def test_generator_is_deterministic() -> None:
    again = generate_benchmark()
    assert [t.amount for t in again.transactions] == [t.amount for t in _BENCH.transactions]
    assert again.cases == _BENCH.cases


def test_core_patterns_are_all_caught() -> None:
    assert _slice(DUPLICATE, "core_exact_pair") == 1.0
    assert _slice(STRUCTURING, "core_in_band") == 1.0
    assert _slice(ROUND_DOLLAR, "core_exact_thousand") == 1.0
    assert _slice(SPLIT, "core_three_in_window") == 1.0
    assert _slice(VENDOR_EMPLOYEE, "core_exact_account") == 1.0


def test_hard_negatives_are_not_flagged() -> None:
    assert _slice(DUPLICATE, "hard_negative_monthly_recurring") == 0.0
    assert _slice(STRUCTURING, "hard_negative_just_over") == 0.0
    assert _slice(STRUCTURING, "hard_negative_well_under") == 0.0
    assert _slice(SPLIT, "hard_negative_two_small_invoices") == 0.0
    assert _slice(VENDOR_EMPLOYEE, "hard_negative_own_account") == 0.0


def test_precision_and_recall_floors() -> None:
    floors = {
        DUPLICATE: (0.95, 0.99),
        STRUCTURING: (0.60, 0.99),
        ROUND_DOLLAR: (0.99, 0.99),
        SPLIT: (0.55, 0.99),
        VENDOR_EMPLOYEE: (0.99, 0.99),
    }
    for rule, (p_floor, r_floor) in floors.items():
        result = _RESULT.rules[rule]
        assert result.precision is not None
        assert result.recall is not None
        assert result.precision >= p_floor, rule
        assert result.recall >= r_floor, rule


def test_evasion_variants_are_caught() -> None:
    assert _slice(DUPLICATE, "evasion_vendor_suffix") == 1.0
    assert _slice(DUPLICATE, "evasion_amount_off_by_cents") == 1.0
    assert _slice(SPLIT, "evasion_spread_wider_than_window") == 1.0
    assert _slice(VENDOR_EMPLOYEE, "evasion_formatted_account") == 1.0


def test_known_precision_gaps_are_pinned() -> None:
    # Structuring and split flags on clean spend are inherent to a band/amount rule. If these
    # drop, update the floors above and docs/engineering/RULE_BENCHMARK.md.
    assert _RESULT.rules[STRUCTURING].clean_false_positives > 0
    assert _RESULT.rules[SPLIT].clean_false_positives > 0


def test_benford_separates_clean_from_fabricated() -> None:
    assert not _RESULT.benford_fires_on_clean
    assert _RESULT.benford_fires_on_fabricated
