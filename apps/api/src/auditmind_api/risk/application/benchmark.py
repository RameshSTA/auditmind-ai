"""A larger, reproducible, labelled benchmark for the rule engine.

The standing eval (``standing_eval.py``) scores the rules on the 170 sample transactions, where
most rules have one planted case. That proves little about accuracy. This module generates a
seeded synthetic population with hundreds of planted cases per rule, and, more importantly,
three kinds of case that a real review would care about:

* **core positives**: the textbook pattern the rule was built for.
* **evasion positives**: the same fraud with a small, realistic change (a vendor name with a
  legal suffix, an amount off by cents, a bank account written with dashes, payments spread a
  little wider than the window). A human would call these the same fraud, so they are labelled
  as expected flags. Where the rule misses them, recall on that slice shows the gap.
* **hard negatives**: legitimate look-alikes (rent paid monthly at the same amount, two small
  invoices in one week, payments just over a threshold). The rule must not flag these.

Everything else in the population is clean spend. Clean transactions that a rule happens to
flag count as false positives, because that is what an auditor would see.

The generator is pure and deterministic for a given seed. Nothing here touches a database.
Ground truth is by construction (we planted it), never derived from the rules under test.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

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

DUPLICATE = "duplicate_payment"
STRUCTURING = "threshold_structuring"
ROUND_DOLLAR = "round_dollar"
SPLIT = "split_payment"
VENDOR_EMPLOYEE = "vendor_employee_match"

_BASE_DATE = date(2025, 1, 1)
_ENGAGEMENT = "benchmark-engagement"
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class Case:
    transaction_id: str
    rule: str
    slice_name: str
    expect_flag: bool


@dataclass
class Benchmark:
    transactions: list[Transaction]
    cases: list[Case]
    roster: list[EmployeeRecord]
    # Population-level Benford check: one clean population, one fabricated.
    clean_population: list[Transaction] = field(default_factory=list)
    fabricated_population: list[Transaction] = field(default_factory=list)


class _Builder:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)  # noqa: S311 - seeded test data, not security
        self.transactions: list[Transaction] = []
        self.cases: list[Case] = []
        self._n = 0

    def _amount(self, low: float, high: float) -> Decimal:
        return Decimal(str(round(self.rng.uniform(low, high), 2))).quantize(_CENT)

    def _date(self) -> date:
        return _BASE_DATE + timedelta(days=self.rng.randint(0, 364))

    def add(
        self,
        amount: Decimal,
        when: date,
        vendor: str,
        *,
        bank_account: str | None = None,
        case: tuple[str, str, bool] | None = None,
    ) -> str:
        self._n += 1
        tx_id = f"BM-{self._n:05d}"
        payload: dict[str, object] = {"vendor_name": vendor}
        if bank_account is not None:
            payload["bank_account"] = bank_account
        self.transactions.append(
            Transaction(
                id=tx_id,
                engagement_id=_ENGAGEMENT,
                source_system="benchmark",
                amount=amount,
                currency="AUD",
                transaction_date=when,
                raw_payload=payload,
                created_by="benchmark",
                created_at=datetime(2025, 1, 1, tzinfo=UTC),
            )
        )
        if case is not None:
            self.cases.append(Case(tx_id, case[0], case[1], case[2]))
        return tx_id


def _clean_amount(rng: random.Random) -> Decimal:
    # Log-uniform over whole decades ($100 to $100,000) follows Benford's Law exactly, like
    # real mixed spend does. Part of this lands in the structuring band; that is deliberate.
    value = 10 ** rng.uniform(2, 5)
    return Decimal(str(round(value, 2))).quantize(_CENT)


def generate_benchmark(seed: int = 20261210, n_clean: int = 4000) -> Benchmark:
    b = _Builder(seed)
    rng = b.rng

    # --- Clean spend: many vendors, unique cents, spread over the year.
    for _ in range(n_clean):
        b.add(_clean_amount(rng), b._date(), f"Supplier {rng.randint(1, 400):03d}")

    # --- Duplicate payments.
    for i in range(60):  # core: same vendor, same amount, 0 to 3 days apart
        amount, when, vendor = b._amount(200, 9000), b._date(), f"Dup Core {i:03d}"
        b.add(amount, when, vendor)
        b.add(
            amount,
            when + timedelta(days=rng.randint(0, 3)),
            vendor,
            case=(DUPLICATE, "core_exact_pair", True),
        )
    for i in range(30):  # evasion: second invoice under a vendor name with a legal suffix
        amount, when, vendor = b._amount(200, 9000), b._date(), f"Dup Name {i:03d}"
        b.add(amount, when, vendor)
        b.add(
            amount,
            when + timedelta(days=rng.randint(0, 3)),
            f"{vendor} Pty Ltd",
            case=(DUPLICATE, "evasion_vendor_suffix", True),
        )
    for i in range(30):  # evasion: amount differs by a few cents
        amount, when, vendor = b._amount(200, 9000), b._date(), f"Dup Cents {i:03d}"
        b.add(amount, when, vendor)
        b.add(
            amount + Decimal(str(rng.choice([0.01, 0.05, 0.50]))),
            when + timedelta(days=1),
            vendor,
            case=(DUPLICATE, "evasion_amount_off_by_cents", True),
        )
    for i in range(60):  # hard negative: monthly recurring charge, same vendor and amount
        amount, when, vendor = b._amount(500, 9000), b._date(), f"Rent Co {i:03d}"
        b.add(amount, when, vendor)
        b.add(
            amount,
            when + timedelta(days=rng.randint(28, 35)),
            vendor,
            case=(DUPLICATE, "hard_negative_monthly_recurring", False),
        )

    # --- Threshold structuring (threshold 10,000, band 9,500 to 9,999.99).
    for _ in range(60):
        b.add(
            b._amount(9500, 9999.99),
            b._date(),
            f"Struct Co {rng.randint(1, 50):03d}",
            case=(STRUCTURING, "core_in_band", True),
        )
    for _ in range(40):
        b.add(
            b._amount(10000, 10600),
            b._date(),
            f"Over Co {rng.randint(1, 50):03d}",
            case=(STRUCTURING, "hard_negative_just_over", False),
        )
    for _ in range(40):
        b.add(
            b._amount(8000, 9400),
            b._date(),
            f"Under Co {rng.randint(1, 50):03d}",
            case=(STRUCTURING, "hard_negative_well_under", False),
        )

    # --- Round dollar (definitional: an exact multiple of $1,000).
    for i in range(40):
        b.add(
            Decimal(rng.randint(2, 9) * 1000),
            b._date(),
            f"Round Co {i:03d}",
            case=(ROUND_DOLLAR, "core_exact_thousand", True),
        )

    # --- Split payments (individually under the band, together over the threshold).
    for i in range(40):  # core: three payments within 5 days
        vendor, when = f"Split Core {i:03d}", b._date()
        base = rng.uniform(3500, 4800)
        for k in range(3):
            tx = b.add(
                Decimal(str(round(base + rng.uniform(-40, 40), 2))).quantize(_CENT),
                when + timedelta(days=k * 2),
                vendor,
            )
            if k == 2:
                b.cases.append(Case(tx, SPLIT, "core_three_in_window", True))
    for i in range(30):  # evasion: the same split spread over 9 to 14 days
        vendor, when = f"Split Wide {i:03d}", b._date()
        base = rng.uniform(3500, 4800)
        for k in range(3):
            tx = b.add(
                Decimal(str(round(base + rng.uniform(-40, 40), 2))).quantize(_CENT),
                when + timedelta(days=k * rng.randint(5, 7)),
                vendor,
            )
            if k == 2:
                b.cases.append(Case(tx, SPLIT, "evasion_spread_wider_than_window", True))
    for i in range(40):  # hard negative: two small invoices in one week, well under threshold
        vendor, when = f"Small Co {i:03d}", b._date()
        b.add(b._amount(1000, 3000), when, vendor)
        b.add(
            b._amount(1000, 3000),
            when + timedelta(days=3),
            vendor,
            case=(SPLIT, "hard_negative_two_small_invoices", False),
        )

    # --- Vendor equals employee (shared bank account).
    roster = [
        EmployeeRecord(f"Employee {i:03d}", f"06200{rng.randint(1_000_000, 9_999_999)}")
        for i in range(60)
    ]
    for i, emp in enumerate(roster[:30]):  # core: exact account match
        b.add(
            b._amount(800, 7000),
            b._date(),
            f"Shell Core {i:03d}",
            bank_account=emp.bank_account,
            case=(VENDOR_EMPLOYEE, "core_exact_account", True),
        )
    for i, emp in enumerate(roster[30:50]):  # evasion: same account written with dashes
        acct = emp.bank_account
        formatted = f"{acct[:3]}-{acct[3:6]}-{acct[6:]}"
        b.add(
            b._amount(800, 7000),
            b._date(),
            f"Shell Fmt {i:03d}",
            bank_account=formatted,
            case=(VENDOR_EMPLOYEE, "evasion_formatted_account", True),
        )
    for i in range(150):  # hard negative: ordinary vendor with its own account
        b.add(
            b._amount(800, 7000),
            b._date(),
            f"Honest Co {i:03d}",
            bank_account=f"07100{rng.randint(1_000_000, 9_999_999)}",
            case=(VENDOR_EMPLOYEE, "hard_negative_own_account", False),
        )

    # --- Benford, population level.
    clean_pop = [t for t in b.transactions if t.raw_payload["vendor_name"].startswith("Supplier")]
    fabricated: list[Transaction] = []
    fb = _Builder(seed + 1)
    for _ in range(600):
        # A person inventing numbers favours mid-to-high leading digits.
        lead = fb.rng.choice([5, 6, 7, 7, 8, 8, 9, 9])
        fb.add(
            Decimal(
                str(round(lead * 10 ** fb.rng.randint(2, 3) + fb.rng.uniform(0, 99), 2))
            ).quantize(_CENT),
            fb._date(),
            "Invented Co",
        )
    fabricated = fb.transactions

    return Benchmark(b.transactions, b.cases, roster, clean_pop, fabricated)


@dataclass(frozen=True)
class SliceResult:
    slice_name: str
    expect_flag: bool
    total: int
    flagged: int

    @property
    def rate(self) -> float:
        return self.flagged / self.total if self.total else 0.0


@dataclass(frozen=True)
class RuleResult:
    rule: str
    true_positives: int
    false_positives: int
    false_negatives: int
    clean_false_positives: int
    slices: list[SliceResult]

    @property
    def precision(self) -> float | None:
        flagged = self.true_positives + self.false_positives
        return self.true_positives / flagged if flagged else None

    @property
    def recall(self) -> float | None:
        expected = self.true_positives + self.false_negatives
        return self.true_positives / expected if expected else None


@dataclass(frozen=True)
class BenchmarkResult:
    rules: dict[str, RuleResult]
    benford_fires_on_clean: bool
    benford_fires_on_fabricated: bool


def _flagged(candidates: list[AnomalyCandidate], kind: AnomalyType) -> set[str]:
    return {c.transaction_id for c in candidates if c.anomaly_type == kind and c.transaction_id}


def run_benchmark(bench: Benchmark | None = None) -> BenchmarkResult:
    bench = bench or generate_benchmark()
    txns = bench.transactions
    both = detect_threshold_and_round_dollar(txns)
    flagged_by_rule: dict[str, set[str]] = {
        DUPLICATE: _flagged(detect_duplicate_payments(txns), AnomalyType.DUPLICATE_PAYMENT),
        STRUCTURING: _flagged(both, AnomalyType.THRESHOLD_STRUCTURING),
        ROUND_DOLLAR: _flagged(both, AnomalyType.ROUND_DOLLAR),
        SPLIT: _flagged(detect_split_payments(txns), AnomalyType.SPLIT_PAYMENT),
        VENDOR_EMPLOYEE: _flagged(
            detect_vendor_employee_matches(txns, bench.roster), AnomalyType.VENDOR_EMPLOYEE_MATCH
        ),
    }
    rules: dict[str, RuleResult] = {}
    for rule, flagged in flagged_by_rule.items():
        cases = [c for c in bench.cases if c.rule == rule]
        positives = {c.transaction_id for c in cases if c.expect_flag}
        planted = {c.transaction_id for c in cases}
        slices: dict[tuple[str, bool], list[Case]] = {}
        for c in cases:
            slices.setdefault((c.slice_name, c.expect_flag), []).append(c)
        slice_results = [
            SliceResult(name, expect, len(cs), sum(c.transaction_id in flagged for c in cs))
            for (name, expect), cs in sorted(slices.items())
        ]
        # Evasion slices contain a planted partner transaction that is not itself a case row
        # (e.g. the first invoice of a pair), so anything flagged outside the case rows is
        # counted here as a false positive. That is what a reviewer would have to look at.
        rules[rule] = RuleResult(
            rule=rule,
            true_positives=len(flagged & positives),
            false_positives=len(flagged - positives),
            false_negatives=len(positives - flagged),
            clean_false_positives=len(flagged - planted),
            slices=slice_results,
        )
    return BenchmarkResult(
        rules=rules,
        benford_fires_on_clean=detect_benford_deviation(bench.clean_population) is not None,
        benford_fires_on_fabricated=(
            detect_benford_deviation(bench.fabricated_population) is not None
        ),
    )


def render_markdown(result: BenchmarkResult, *, seed: int, n_transactions: int) -> str:
    def pct(v: float | None) -> str:
        return "n/a" if v is None else f"{v * 100:.1f}%"

    lines = [
        "# Rule engine benchmark",
        "",
        f"Seeded synthetic population ({n_transactions} transactions, seed {seed}).",
        "Ground truth is planted by construction.",
        "Regenerate with `python scripts/run_benchmark.py`.",
        "",
        "| Rule | Precision | Recall | True pos | False pos | Missed | False pos on clean spend |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in result.rules.values():
        lines.append(
            f"| {r.rule} | {pct(r.precision)} | {pct(r.recall)} | {r.true_positives} | "
            f"{r.false_positives} | {r.false_negatives} | {r.clean_false_positives} |"
        )
    lines += [
        "",
        "## By slice",
        "",
        "Positive slices show how many planted frauds were caught. Hard-negative slices show",
        "how many legitimate look-alikes were wrongly flagged.",
        "",
        "| Rule | Slice | Should flag | Cases | Flagged | Rate |",
        "|---|---|---|---|---|---|",
    ]
    for r in result.rules.values():
        for s in r.slices:
            lines.append(
                f"| {r.rule} | {s.slice_name} | {'yes' if s.expect_flag else 'no'} | "
                f"{s.total} | {s.flagged} | {pct(s.rate)} |"
            )
    lines += [
        "",
        "## Benford (population level)",
        "",
        f"- Fires on a clean, Benford-shaped population: "
        f"{'yes (false alarm)' if result.benford_fires_on_clean else 'no (correct)'}",
        f"- Fires on a fabricated population: "
        f"{'yes (correct)' if result.benford_fires_on_fabricated else 'no (missed)'}",
        "",
    ]
    return "\n".join(lines)
