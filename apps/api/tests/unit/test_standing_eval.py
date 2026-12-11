"""Unit tests for the standing rule-engine evaluation (Wave 2, item 5; extended Wave 3).

The numbers asserted here are the MEASURED numbers on the 170-transaction
sample set (recomputed 2026-12-03 with the real rule engine) — they are the
evaluation's ground truth, not aspirational targets:

* duplicate payment: precision 1.00, recall 0.50 — the only false negative is
  the Acme pair (TXN-1169, 42 days after TXN-1168), outside the rule's
  3-day proximity window by design.
* threshold structuring: precision 6/11, recall 1.00 — the six planted
  near-threshold transactions are all found; five genuine near-threshold
  payments are the false positives.
* round-dollar: precision/recall 1.00, but definitional (its ground truth IS
  its definition), so it must never be presented as detection performance.
* vendor-employee match: precision/recall 1.00 on the single planted positive
  (TXN-1170, Keystone — bank account shared with employee J. Alvarez).
* split payment: NOT measurable — no planted split scenario — so precision and
  recall are None and the flagged count (TXN-1104, Redwood) is reported.
* Benford deviation: fires with MAD 0.043198… (≈ 0.0432, HIGH severity) —
  reported as an observation, never scored as precision/recall.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from auditmind_api.risk.application.standing_eval import (
    evaluate_rules,
    load_employee_roster,
    load_eval_labels,
)
from auditmind_api.risk.domain.entities import Transaction

_SAMPLE_DIR = Path(__file__).resolve().parents[4] / "sample-data"


def _sample_transactions() -> list[Transaction]:
    rows = json.loads((_SAMPLE_DIR / "transactions.json").read_text())["transactions"]
    return [
        Transaction(
            id=f"txn-{index}",
            engagement_id="e1",
            source_system="sample",
            amount=Decimal(str(row["amount"])),
            currency=row.get("currency", "USD"),
            transaction_date=date.fromisoformat(row["transaction_date"]),
            raw_payload=row,
            created_by="seed",
            created_at=datetime.now(UTC),
        )
        for index, row in enumerate(rows)
    ]


def _by_rule(result) -> dict[str, object]:
    return {rule.rule: rule for rule in result.rules}


def test_labels_load_from_sample_data() -> None:
    labels = load_eval_labels()
    assert labels
    assert labels["duplicate_payment"]["expected_flagged_external_ids"] == [
        "TXN-1161",
        "TXN-1169",
    ]
    assert labels["threshold_structuring"]["expected_flagged_external_ids"] == [
        f"TXN-116{i}" for i in range(2, 8)
    ]


def test_standing_eval_measured_numbers() -> None:
    result = evaluate_rules(_sample_transactions(), load_eval_labels())

    assert result.labels_available is True
    assert result.transaction_count == 170
    assert result.roster_available is True
    rules = _by_rule(result)

    duplicate = rules["duplicate_payment"]
    assert duplicate.flagged_external_ids == ("TXN-1161",)
    assert duplicate.expected_external_ids == ("TXN-1161", "TXN-1169")
    assert duplicate.precision == 1.0
    assert duplicate.recall == 0.5
    assert duplicate.true_positives == 1
    assert duplicate.false_negatives == 1

    structuring = rules["threshold_structuring"]
    assert structuring.precision == pytest.approx(6 / 11)
    assert structuring.recall == 1.0
    assert structuring.true_positives == 6
    assert structuring.false_positives == 5
    assert structuring.false_negatives == 0
    assert set(structuring.flagged_external_ids) - set(structuring.expected_external_ids) == {
        "TXN-1082",
        "TXN-1091",
        "TXN-1130",
        "TXN-1134",
        "TXN-1153",
    }

    round_dollar = rules["round_dollar"]
    assert round_dollar.precision == 1.0
    assert round_dollar.recall == 1.0
    assert round_dollar.definitional is True
    assert round_dollar.flagged_external_ids == ("TXN-1168", "TXN-1169")

    vendor_employee = rules["vendor_employee_match"]
    assert vendor_employee.precision == 1.0
    assert vendor_employee.recall == 1.0
    assert vendor_employee.true_positives == 1
    assert vendor_employee.false_positives == 0
    assert vendor_employee.flagged_external_ids == ("TXN-1170",)
    assert vendor_employee.expected_external_ids == ("TXN-1170",)

    split = rules["split_payment"]
    # No planted split scenario: not measurable — precision/recall are None,
    # never a 0.00 — and only the flagged count is reported.
    assert split.measurable is False
    assert split.precision is None
    assert split.recall is None
    # TXN-1124 and TXN-1125 (Ironclad) no longer flag: their amounts differ by more than 25%.
    # TXN-1104 (Redwood, with TXN-1101, 9 days apart, similar size) flags incidentally under
    # the 14-day window. No planted scenario, so it is reported as a count only.
    assert split.flagged_external_ids == ("TXN-1104",)

    assert result.benford_fired is True
    assert result.benford_mad == pytest.approx(0.0432, abs=0.0005)
    assert result.benford_sample_size == 170


def test_standing_eval_without_roster_reports_no_vendor_employee_data() -> None:
    result = evaluate_rules(_sample_transactions(), load_eval_labels(), employees=[])
    assert result.roster_available is False
    rules = _by_rule(result)
    vendor_employee = rules["vendor_employee_match"]
    assert vendor_employee.flagged_external_ids == ()
    assert vendor_employee.true_positives == 0
    assert vendor_employee.false_negatives == 1
    # Nothing flagged: precision has no denominator, so it is None — never
    # the 1.0 the old zero-denominator default reported from no data.
    assert vendor_employee.precision is None
    assert vendor_employee.recall == 0.0


def test_zero_denominator_reports_none_never_one() -> None:
    """FIX 4: a zero denominator is a missing measurement, not a perfect
    score. All three zero-denominator shapes report None for the affected
    side, and a real 0.0 stays a real 0.0 where the denominator exists."""
    labels_none_expected = {
        "duplicate_payment": {"expected_flagged_external_ids": []},
        "threshold_structuring": {"expected_flagged_external_ids": []},
        "vendor_employee_match": {"expected_flagged_external_ids": []},
    }
    # Sample transactions flag TXN-1161 as a duplicate but nothing is
    # expected: precision is a real 0.0, recall has no denominator.
    result = evaluate_rules(_sample_transactions(), labels_none_expected)
    duplicate = _by_rule(result)["duplicate_payment"]
    assert duplicate.true_positives == 0
    assert duplicate.false_positives == 1
    assert duplicate.precision == 0.0
    assert duplicate.recall is None

    labels_expected = {
        "duplicate_payment": {"expected_flagged_external_ids": ["TXN-1161"]},
        "threshold_structuring": {"expected_flagged_external_ids": []},
        "vendor_employee_match": {"expected_flagged_external_ids": []},
    }
    # No transactions at all: nothing flagged and one expected — precision
    # has no denominator, recall is a real 0.0.
    result = evaluate_rules([], labels_expected)
    duplicate = _by_rule(result)["duplicate_payment"]
    assert duplicate.true_positives == 0
    assert duplicate.false_negatives == 1
    assert duplicate.precision is None
    assert duplicate.recall == 0.0

    # Neither flagged nor expected: both sides are None.
    result = evaluate_rules([], labels_none_expected)
    duplicate = _by_rule(result)["duplicate_payment"]
    assert duplicate.precision is None
    assert duplicate.recall is None


def test_employee_roster_loads_from_sample_data() -> None:
    roster = load_employee_roster()
    assert [e.name for e in roster] == ["J. Alvarez", "Priya Nandakumar", "Sam Okafor"]


def test_standing_eval_without_labels_reports_no_rule_scores() -> None:
    result = evaluate_rules(_sample_transactions(), {})
    assert result.labels_available is False
    assert result.rules == ()
    # The population-level Benford observation still stands on its own.
    assert result.benford_fired is True
    assert result.benford_mad == pytest.approx(0.0432, abs=0.0005)


def test_standing_eval_to_dict_is_json_serialisable() -> None:
    result = evaluate_rules(_sample_transactions(), load_eval_labels())
    assert json.dumps(result.to_dict())
    assert result.to_dict()["labels_available"] is True
