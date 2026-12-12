"""Standing evaluation of the rule engine against labelled sample data (Wave 2, item 5;
extended Wave 3, Phase 1, with the split-payment and vendor-employee match rules).

The standing set is the 170 sample transactions (``sample-data/transactions.json``)
with the ground-truth labels in ``sample-data/eval-labels.json`` (planted scenarios
from ``sample-data/manifest.json``) and the employee roster in
``sample-data/employee-roster.json``. This module is pure — it runs the real rule
functions (``application/rules.py``) over real ``Transaction`` entities and scores
them against the labels — so the numbers it reports are the rule engine's actual
behaviour on the labelled population, not a fixture's opinion of it.

Per rule, per transaction:

* **duplicate_payment** — expected flagged = the later transaction of each
  planted duplicate pair (``TXN-1161`` Meridian, ``TXN-1169`` Acme). Measured:
  precision 1.00, recall 0.50 — the 3-day proximity window misses the 42-day
  Acme pair by design, and recall is the number that says so.
* **threshold_structuring** — expected flagged = the six planted just-under-
  ``$10,000`` transactions. Measured: precision 0.545 (6/11), recall 1.00 —
  five incidental near-threshold transactions are false positives.
* **round_dollar** — the label *is* the rule's definition (exact multiple of
  ``$1,000``); precision/recall 1.00 is a definitional check, labelled as such
  in the result (``definitional: true``), never presented as detection
  performance.
* **split_payment** — no planted split scenario exists, so precision/recall are
  NOT measurable on this population: the result reports the flagged count
  (``TXN-1124``, Ironclad, with ``TXN-1125``) with ``measurable: false`` and
  ``precision``/``recall`` null, never a 0.00 that would read as "the rule is
  always wrong".
* **vendor_employee_match** — expected flagged = the planted ``TXN-1170``
  (Keystone, bank account shared with employee J. Alvarez). Measured:
  precision 1.00, recall 1.00 — on a single planted positive (n=1), reported
  with that caveat, not as a generalisable rate. With no roster the rule
  reports no data (``roster_available: false``), never a clearance.
* **benford_deviation** — population-level, no per-transaction label: reported
  as observed (fired or not, with the MAD and the sample size), never scored as
  precision/recall. Labelled unreliable under ~1,000 records — the sample
  population (n=170) is far below that, so a fired Benford is a weak signal.
  Measured on the sample data: fires, MAD 0.0432, n=170.

Labels are keyed by ``external_id`` (``raw_payload["external_id"]``) so they
apply to any engagement seeded with the sample data. A transaction the labels
do not mention is simply not part of the labelled population for its rule.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from auditmind_api.risk.application.rule_catalog import get_rule_metadata
from auditmind_api.risk.application.rules import (
    AnomalyCandidate,
    EmployeeRecord,
    detect_benford_deviation,
    detect_duplicate_payments,
    detect_split_payments,
    detect_threshold_and_round_dollar,
    detect_vendor_employee_matches,
)
from auditmind_api.risk.domain.entities import AnomalyType, Transaction

DEFAULT_LABELS_PATH = Path(__file__).resolve().parents[6] / "sample-data" / "eval-labels.json"
DEFAULT_ROSTER_PATH = Path(__file__).resolve().parents[6] / "sample-data" / "employee-roster.json"


@dataclass(frozen=True)
class RuleEval:
    """Precision/recall for one rule over the labelled population.

    ``precision``/``recall`` are ``None`` (not 0.0, and never 1.0) when the
    rule is not measurable on this population — no ground truth exists — or
    when the denominator is zero (nothing flagged, so precision has no
    meaning; nothing expected, so recall has none), so a missing
    measurement can never be mistaken for a failed — or a perfect — one."""

    rule: str
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float | None
    recall: float | None
    flagged_external_ids: tuple[str, ...] = ()
    expected_external_ids: tuple[str, ...] = ()
    definitional: bool = False
    measurable: bool = True
    notes: str = ""


@dataclass(frozen=True)
class StandingEvalResult:
    """The whole standing-eval run: per-rule metrics plus the population-level
    Benford observation. ``labels_available`` is false when no label file could
    be loaded — the run then reports the raw flagged counts only, never
    invented precision/recall."""

    engagement_id: str
    transaction_count: int
    labels_available: bool
    rules: tuple[RuleEval, ...] = ()
    benford_fired: bool = False
    benford_mad: float | None = None
    benford_sample_size: int | None = None
    benford_notes: str = ""
    roster_available: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "engagement_id": self.engagement_id,
            "transaction_count": self.transaction_count,
            "labels_available": self.labels_available,
            "roster_available": self.roster_available,
            "rules": [
                {
                    "rule": r.rule,
                    "true_positives": r.true_positives,
                    "false_positives": r.false_positives,
                    "false_negatives": r.false_negatives,
                    "precision": r.precision,
                    "recall": r.recall,
                    "flagged_external_ids": list(r.flagged_external_ids),
                    "expected_external_ids": list(r.expected_external_ids),
                    "definitional": r.definitional,
                    "measurable": r.measurable,
                    "expected_false_positive_rate": (
                        (meta.expected_false_positive_rate)
                        if (meta := get_rule_metadata(r.rule)) is not None
                        else ""
                    ),
                    "reliability_note": (
                        (meta.reliability_note)
                        if (meta := get_rule_metadata(r.rule)) is not None
                        else ""
                    ),
                    "notes": r.notes,
                }
                for r in self.rules
            ],
            "benford_fired": self.benford_fired,
            "benford_mad": self.benford_mad,
            "benford_sample_size": self.benford_sample_size,
            "benford_notes": self.benford_notes,
        }


def load_eval_labels(path: Path = DEFAULT_LABELS_PATH) -> dict[str, object]:
    """Loads ``sample-data/eval-labels.json``; returns an empty dict when the
    file is absent (an installed layout without the sample data), so the caller
    degrades to labels-unavailable rather than crashing."""
    try:
        return dict(json.loads(path.read_text()))
    except (OSError, ValueError):
        return {}


def load_employee_roster(path: Path = DEFAULT_ROSTER_PATH) -> list[EmployeeRecord]:
    """Loads ``sample-data/employee-roster.json`` (``{"employees": [...]}`` or a
    plain list); returns an empty list when the file is absent or malformed, so
    the vendor-employee rule degrades to no-data rather than crashing. A real
    engagement supplies its own roster — this default file is demo data only."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    rows = raw.get("employees") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    roster: list[EmployeeRecord] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        account = row.get("bank_account")
        if isinstance(name, str) and isinstance(account, str) and name and account:
            roster.append(EmployeeRecord(name=name, bank_account=account))
    return roster


def _external_id(transaction: Transaction) -> str | None:
    raw = transaction.raw_payload.get("external_id")
    return raw if isinstance(raw, str) else None


def _precision_recall(
    *, flagged: set[str], expected: set[str]
) -> tuple[int, int, int, float | None, float | None]:
    """Precision/recall for one rule. A zero denominator is a missing
    measurement, not a perfect one: precision is ``None`` when nothing was
    flagged (``tp + fp == 0``) and recall is ``None`` when nothing was
    expected (``tp + fn == 0``) — the same rule the split-payment branch
    already follows by reporting ``None`` for an unmeasurable rule. Returning
    1.0 for either case would claim perfect performance from no data."""
    tp = len(flagged & expected)
    fp = len(flagged - expected)
    fn = len(expected - flagged)
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    return tp, fp, fn, precision, recall


def evaluate_rules(
    transactions: list[Transaction],
    labels: dict[str, object],
    *,
    engagement_id: str = "",
    employees: list[EmployeeRecord] | None = None,
    structuring_threshold: Decimal = Decimal("10000"),
    structuring_floor_pct: float = 0.95,
    duplicate_window_days: int = 3,
    split_window_days: int = 14,
) -> StandingEvalResult:
    """Runs the rule engine over ``transactions`` and scores it against ``labels``.

    ``employees`` defaults to the sample-data roster when ``None`` (the demo
    engagement's roster); pass an explicit empty list to score the no-roster
    case, where the vendor-employee rule reports no data. The threshold /
    window parameters are the *currently approved* rule-config values when the
    caller passes them (the service reads the rule-config store); the defaults
    are the engine defaults."""
    if employees is None:
        employees = load_employee_roster()
    by_id = {t.id: _external_id(t) for t in transactions}
    candidates = _all_candidates(
        transactions,
        employees=employees,
        structuring_threshold=structuring_threshold,
        structuring_floor_pct=structuring_floor_pct,
        duplicate_window_days=duplicate_window_days,
        split_window_days=split_window_days,
    )

    def flagged_external_ids(anomaly_type: AnomalyType) -> set[str]:
        ids: set[str] = set()
        for candidate in candidates:
            if candidate.anomaly_type != anomaly_type:
                continue
            if candidate.transaction_id is None:
                continue
            external_id = by_id.get(candidate.transaction_id)
            if external_id is not None:
                ids.add(external_id)
        return ids

    labels_available = bool(labels)
    rules: list[RuleEval] = []
    if labels_available:
        expected_dup = _expected_ids(labels, "duplicate_payment")
        expected_struct = _expected_ids(labels, "threshold_structuring")
        expected_vendor_employee = _expected_ids(labels, "vendor_employee_match")
        flagged_dup = flagged_external_ids(AnomalyType.DUPLICATE_PAYMENT)
        flagged_struct = flagged_external_ids(AnomalyType.THRESHOLD_STRUCTURING)
        flagged_round = flagged_external_ids(AnomalyType.ROUND_DOLLAR)
        flagged_split = flagged_external_ids(AnomalyType.SPLIT_PAYMENT)
        flagged_vendor_employee = flagged_external_ids(AnomalyType.VENDOR_EMPLOYEE_MATCH)
        # Round-dollar ground truth is its definition: the expected set is
        # exactly the flagged set's own definition — computed from the data,
        # not from a label list.
        expected_round: set[str] = set()
        for txn in transactions:
            ext = _external_id(txn)
            if ext is not None and txn.amount >= 1000 and txn.amount % 1000 == 0:
                expected_round.add(ext)
        for rule, flagged, expected, definitional, measurable, notes in (
            (
                AnomalyType.DUPLICATE_PAYMENT.value,
                flagged_dup,
                expected_dup,
                False,
                True,
                _label_notes(labels, "duplicate_payment"),
            ),
            (
                AnomalyType.THRESHOLD_STRUCTURING.value,
                flagged_struct,
                expected_struct,
                False,
                True,
                _label_notes(labels, "threshold_structuring"),
            ),
            (
                AnomalyType.ROUND_DOLLAR.value,
                flagged_round,
                expected_round,
                True,
                True,
                _label_notes(labels, "round_dollar"),
            ),
            (
                AnomalyType.VENDOR_EMPLOYEE_MATCH.value,
                flagged_vendor_employee,
                expected_vendor_employee,
                False,
                True,
                _label_notes(labels, "vendor_employee_match"),
            ),
        ):
            tp, fp, fn, precision, recall = _precision_recall(flagged=flagged, expected=expected)
            rules.append(
                RuleEval(
                    rule=rule,
                    true_positives=tp,
                    false_positives=fp,
                    false_negatives=fn,
                    precision=precision,
                    recall=recall,
                    flagged_external_ids=tuple(sorted(flagged)),
                    expected_external_ids=tuple(sorted(expected)),
                    definitional=definitional,
                    measurable=measurable,
                    notes=notes,
                )
            )
        # Split payments: no planted scenario, so no ground truth — report the
        # flagged count with precision/recall null, never a 0.00. The expected
        # set is empty by design (see eval-labels.json), and scoring it as a
        # 0-precision rule would be a false statement about the rule.
        rules.append(
            RuleEval(
                rule=AnomalyType.SPLIT_PAYMENT.value,
                true_positives=0,
                false_positives=0,
                false_negatives=0,
                precision=None,
                recall=None,
                flagged_external_ids=tuple(sorted(flagged_split)),
                expected_external_ids=(),
                definitional=False,
                measurable=False,
                notes=_label_notes(labels, "split_payment"),
            )
        )
    benford = detect_benford_deviation(transactions)
    benford_notes = _label_notes(labels, "benford_deviation")
    mad: float | None = None
    benford_sample_size: int | None = None
    if benford is not None:
        try:
            mad = float(benford.details.get("mean_absolute_deviation", ""))
        except (TypeError, ValueError):
            mad = None
        sample_size = benford.details.get("sample_size")
        benford_sample_size = int(sample_size) if isinstance(sample_size, int) else None
    if benford is None:
        # Even when Benford does not fire, the population size is the number
        # that decides whether the test was meaningful at all.
        benford_sample_size = len(transactions)
    return StandingEvalResult(
        engagement_id=engagement_id,
        transaction_count=len(transactions),
        labels_available=labels_available,
        rules=tuple(rules),
        benford_fired=benford is not None,
        benford_mad=mad,
        benford_sample_size=benford_sample_size,
        benford_notes=benford_notes,
        roster_available=bool(employees),
    )


def _label_section(labels: dict[str, object], key: str) -> dict[str, object]:
    section = labels.get(key)
    return section if isinstance(section, dict) else {}


def _expected_ids(labels: dict[str, object], key: str) -> set[str]:
    raw = _label_section(labels, key).get("expected_flagged_external_ids", [])
    if not isinstance(raw, list):
        return set()
    return {str(item) for item in raw}


def _label_notes(labels: dict[str, object], key: str) -> str:
    notes = _label_section(labels, key).get("notes", "")
    return notes if isinstance(notes, str) else ""


def _all_candidates(
    transactions: list[Transaction],
    *,
    employees: list[EmployeeRecord],
    structuring_threshold: Decimal,
    structuring_floor_pct: float,
    duplicate_window_days: int,
    split_window_days: int,
) -> list[AnomalyCandidate]:
    """All rule candidates over the population (the per-transaction rules)."""
    return [
        *detect_duplicate_payments(transactions, date_proximity_days=duplicate_window_days),
        *detect_threshold_and_round_dollar(
            transactions,
            structuring_threshold=structuring_threshold,
            structuring_floor_pct=structuring_floor_pct,
        ),
        *detect_split_payments(
            transactions,
            structuring_threshold=structuring_threshold,
            structuring_floor_pct=structuring_floor_pct,
            window_days=split_window_days,
        ),
        *detect_vendor_employee_matches(transactions, employees),
    ]
