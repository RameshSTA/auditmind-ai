"""The rule catalog — one entry per rule in the engine, each carrying its definition,
threshold, population, and expected false-positive rate.

This is the persisted-metadata home the rules were missing: the engine's thresholds
used to live only as module constants in ``rules.py``. The catalog is the documented
source of truth for what each rule *means* (its ``definition``), what it *measures
against* (``threshold``), what it *runs over* (``population``), and how often it is
*expected to be wrong* (``expected_false_positive_rate``) — and the ``GET
.../risk/rules`` endpoint serves exactly this, merged with the live measured
precision/recall from the standing evaluation, so the in-product view never drifts
from the code.

Two honesty rules apply to the numbers here:

* ``expected_false_positive_rate`` is a *prior* — the rate a reviewer should expect
  before looking at a specific engagement's dispositions — not a measurement. The
  measured rate (from the standing eval, and from auditor dispositions via the
  feedback loop in ``feedback.py``) is reported alongside it, and where the two
  disagree the measured number wins.
* Benford is population-level and unreliable under ~1,000 records: the catalog says
  so on the Benford entry itself (``reliability_note``), and the standing eval
  never scores it as precision/recall. Nigrini's own guidance favours 300+; the
  engine's 50-record floor is a first pass, not forensic rigor.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RuleMetadata:
    """One rule's catalog entry. ``measurable`` is false when the sample data has no
    ground truth for the rule at all (split payments: no planted scenario) — the
    standing eval then reports a flagged count, never precision/recall."""

    rule: str
    name: str
    definition: str
    threshold: str
    population: str
    expected_false_positive_rate: str
    measurable: bool
    reliability_note: str = ""


RULE_CATALOG: tuple[RuleMetadata, ...] = (
    RuleMetadata(
        rule="benford_deviation",
        name="Benford's Law deviation",
        definition=(
            "Population-level: the leading-digit distribution of the engagement's "
            "transaction amounts is compared to Benford's expected distribution; a "
            "mean absolute deviation (MAD) at or above Nigrini's 0.012 marginal / "
            "0.015 nonconformity bands flags the population, not any one transaction."
        ),
        threshold="MAD >= 0.012 (marginal, MEDIUM), >= 0.015 (nonconformity, HIGH); "
        "minimum sample 50 transactions",
        population="Whole engagement transaction population (one verdict per run).",
        expected_false_positive_rate=(
            "High below ~300 records; unreliable below ~1,000 — a small population's "
            "digit distribution deviates by chance alone. No per-transaction "
            "false-positive rate applies: this rule never flags a transaction."
        ),
        measurable=False,
        reliability_note=(
            "Population-level only, unreliable under ~1,000 records (Nigrini favours "
            "300+). Never scored as precision/recall; reported as fired/not-fired "
            "with the MAD."
        ),
    ),
    RuleMetadata(
        rule="duplicate_payment",
        name="Duplicate payment",
        definition=(
            "Same vendor (normalized name, legal suffixes such as Pty Ltd ignored) + amount "
            "within $1.00, paid within 3 days of each other. Flags the later transaction "
            "of the pair."
        ),
        threshold="Amount within $1.00, same normalized vendor name, <= 3 days apart",
        population="Per transaction, over the engagement's transactions.",
        expected_false_positive_rate=(
            "Low (~0-5%): a genuine repeat payment of the same amount to the same "
            "vendor within 3 days is uncommon outside re-invoicing. Measured on the "
            "sample data: precision 1.00 (1/1)."
        ),
        measurable=True,
    ),
    RuleMetadata(
        rule="threshold_structuring",
        name="Threshold structuring",
        definition=(
            "Amount in the top 5% below the $10,000 Tier 2 approval threshold "
            "($9,500-$9,999.99) — sized to stay under a control that would otherwise "
            "trigger extra scrutiny."
        ),
        threshold="Amount in [$9,500, $10,000); threshold $10,000 (configurable per "
        "engagement via the rule-config store)",
        population="Per transaction, over the engagement's transactions.",
        expected_false_positive_rate=(
            "Moderate-high (~45% on the sample data): legitimate amounts cluster "
            "just under round thresholds too. Measured on the sample data: "
            "precision 0.545 (6/11), recall 1.00."
        ),
        measurable=True,
    ),
    RuleMetadata(
        rule="round_dollar",
        name="Round-dollar amount",
        definition=(
            "Amount is an exact multiple of $1,000 and at least $1,000. Legitimate "
            "transactions are rarely exactly round; manually entered figures often are."
        ),
        threshold="Amount % $1,000 == 0 and amount >= $1,000",
        population="Per transaction, over the engagement's transactions.",
        expected_false_positive_rate=(
            "High as a fraud signal, low as a rule: the rule fires exactly on its "
            "own definition, so its 'precision' is definitional (1.00) and says "
            "nothing about fraud. Treat every flag as weak evidence, not a finding."
        ),
        measurable=True,
        reliability_note=(
            "Definitional check only — the label IS the rule's definition. Reported "
            "as such, never presented as detection performance."
        ),
    ),
    RuleMetadata(
        rule="split_payment",
        name="Split payment",
        definition=(
            "Two or more payments of similar size (largest within 25% of smallest) to the "
            "same vendor within 14 days that are "
            "individually below the $10,000 threshold — and below the $9,500 "
            "structuring band, so a payment the structuring rule already flags is "
            "not double-counted — but sum to or above $10,000. Flags the payment "
            "that pushes the window total over the threshold."
        ),
        threshold=">= 2 similar payments, each < $9,500, within 14 days, window total >= $10,000",
        population="Per transaction (the window-closing payment), over the engagement's "
        "transactions.",
        expected_false_positive_rate=(
            "Highest in the engine (unmeasured — no planted split scenario in the "
            "sample data): two ordinary invoices to one vendor in a week are normal. "
            "Every flag needs human review; do not treat a split flag alone as a finding."
        ),
        measurable=False,
        reliability_note=(
            "No ground truth in the sample data: precision/recall are not measurable "
            "there. The standing eval reports the flagged count only."
        ),
    ),
    RuleMetadata(
        rule="vendor_employee_match",
        name="Vendor-employee bank-account match",
        definition=(
            "A payment to a vendor whose bank account (normalized) is also held by an "
            "employee on the engagement's roster — the shell-vendor / diverted-payment "
            "pattern. Returns nothing when no roster is supplied."
        ),
        threshold="Exact normalized bank-account match between a vendor payment and an "
        "employee roster row",
        population="Per transaction, over the engagement's transactions with a bank "
        "account, against the employee roster.",
        expected_false_positive_rate=(
            "Low (~0-5%): a shared bank account between a vendor and an employee is "
            "rarely innocent, though a genuine shared account (e.g. a family business) "
            "is possible. Measured on the sample data: precision 1.00, recall 1.00 "
            "on a single planted positive (n=1) — not a generalisable rate."
        ),
        measurable=True,
        reliability_note=(
            "Needs an employee roster: with no roster the rule reports 'no data', "
            "never a clearance. Only the account's last four characters are stored "
            "in a flag's details."
        ),
    ),
)


def get_rule_metadata(rule: str) -> RuleMetadata | None:
    """One catalog entry by rule id, or None for an unknown id."""
    for entry in RULE_CATALOG:
        if entry.rule == rule:
            return entry
    return None


def rule_catalog_dicts() -> list[dict[str, object]]:
    """The catalog as plain dicts, for the ``GET .../risk/rules`` endpoint."""
    return [
        {
            "rule": entry.rule,
            "name": entry.name,
            "definition": entry.definition,
            "threshold": entry.threshold,
            "population": entry.population,
            "expected_false_positive_rate": entry.expected_false_positive_rate,
            "measurable": entry.measurable,
            "reliability_note": entry.reliability_note,
        }
        for entry in RULE_CATALOG
    ]
