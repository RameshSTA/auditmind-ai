"""Unit tests for the rule catalog — every rule carries its definition, threshold,
population, and expected false-positive rate, and Benford is labelled honestly."""

from __future__ import annotations

from auditmind_api.risk.application.rule_catalog import (
    RULE_CATALOG,
    get_rule_metadata,
    rule_catalog_dicts,
)


def test_catalog_covers_every_rule_in_the_engine() -> None:
    rules = {entry.rule for entry in RULE_CATALOG}
    assert rules == {
        "benford_deviation",
        "duplicate_payment",
        "threshold_structuring",
        "round_dollar",
        "split_payment",
        "vendor_employee_match",
    }


def test_catalog_entries_carry_definition_threshold_population_and_fp_rate() -> None:
    for entry in RULE_CATALOG:
        assert entry.definition.strip()
        assert entry.threshold.strip()
        assert entry.population.strip()
        assert entry.expected_false_positive_rate.strip()
        assert entry.name.strip()


def test_benford_entry_labels_the_small_sample_limit() -> None:
    benford = get_rule_metadata("benford_deviation")
    assert benford is not None
    assert "1,000" in benford.reliability_note
    assert benford.measurable is False


def test_split_entry_is_not_measurable_on_sample_data() -> None:
    split = get_rule_metadata("split_payment")
    assert split is not None
    assert split.measurable is False
    assert "no ground truth" in split.reliability_note.lower()


def test_round_dollar_entry_labels_the_definitional_caveat() -> None:
    round_dollar = get_rule_metadata("round_dollar")
    assert round_dollar is not None
    assert "definitional" in round_dollar.reliability_note.lower()


def test_unknown_rule_returns_none() -> None:
    assert get_rule_metadata("not_a_rule") is None


def test_catalog_dicts_are_json_serialisable() -> None:
    dicts = rule_catalog_dicts()
    assert len(dicts) == len(RULE_CATALOG)
    assert all("expected_false_positive_rate" in d for d in dicts)
