"""Deterministic anomaly explanations (Wave 8, research report Q2g).

What "good" looks like, per the report: (i) a plain-language explanation,
(ii) the numbers behind it, (iii) links to the exact source ledger lines,
(iv) what would disprove it, (v) a confidence plus a "why not higher/lower"
note. The hard part the report names is faithfulness: an LLM explanation can
be plausible but unfaithful — it rationalises a score it did not compute.

The rule this module enforces, in code:

* the engine produces the score and the factual drivers — everything in an
  explanation comes from the rule engine, the ML ensemble
  (``ml_explanations.explain_ml_flag``), or ledger facts computed here from
  the stored population (vendor median, z-score, percentile, peer median,
  weekday, days to period end). Nothing else is a driver.
* an LLM may only *verbalise* those drivers, citing each one as
  ``[driver:<id>]``. :func:`validate_verbalisation` rejects any text that
  cites a driver the engine did not produce — that is the defect the report
  warns about, and the test suite asserts it.
* :func:`verbalise_explanation` is the deterministic, no-LLM verbaliser the
  API returns by default: the summary plus each driver sentence with its
  citation. A future LLM verbalisation must pass
  :func:`validate_verbalisation` before it is stored or shown.

The ACFE cost-of-waiting figure (months undetected × $9,900/month) is the
same figure ``xero_sync.domain.monitoring`` computes — the two constants
are duplicated deliberately (the import-linter forbids a cross-context
import) and a test asserts the two modules agree, so they cannot drift
apart silently. Every figure derived from ACFE carries the benchmark label:
ACFE is a survey of investigated cases, not a population sample.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from decimal import Decimal

from auditmind_api.risk.application.features import normalized_vendor_name
from auditmind_api.risk.application.ml_explanations import VendorContext
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalyExplanation,
    AnomalyType,
    ExplanationDriver,
    ExplanationSourceLink,
    MlFeatureReason,
    RiskScore,
    Transaction,
)

#: ACFE 2024 (Occupational Fraud 2024: A Report to the Nations): median
#: fraud runs 12 months at $9,900/month. Duplicated from
#: ``xero_sync.domain.monitoring`` — see the module docstring; a test asserts
#: the two agree.
ACFE_MEDIAN_MONTHLY_LOSS_USD = Decimal("9900")

ACFE_COST_OF_WAITING_LABEL = (
    "ACFE 2024 benchmark — median fraud runs 12 months undetected at "
    "$9,900/month. Illustrative benchmark, not a prediction for this client."
)

_DRIVER_CITATION_RE = re.compile(r"\[driver:([A-Za-z0-9_]+)\]")

#: What would disprove each driver — deterministic prompts, one per driver
#: family. These are counter-evidence *prompts* (what to go and find), never
#: conclusions: the reviewer still has to find the evidence.
_COUNTER_EVIDENCE: dict[str, str] = {
    "duplicate_match": (
        "Show the two payments settle different invoices or goods, "
        "or that one was voided or credited."
    ),
    "vendor_amount_zscore": (
        "Show an approved contract, purchase order or invoice matching "
        "this amount for this vendor and period."
    ),
    "vendor_amount_multiple": (
        "Show an approved contract, purchase order or invoice matching "
        "this amount for this vendor and period."
    ),
    "vendor_amount_percentile": (
        "Show the business reason this payment is the vendor's largest "
        "(or smallest) in the engagement."
    ),
    "shared_bank_account": (
        "Show the bank account is the vendor's own — for example a "
        "contractor account the vendor legitimately shares."
    ),
    "vendor_newness": ("Show vendor onboarding or a contract predating the first payment."),
    "round_dollar": ("Show the invoice or contract stating this exact round amount."),
    "near_threshold": (
        "Show the approval that covers this amount, or that the approval "
        "threshold does not apply to this payment type."
    ),
    "deviation_from_vendor_average": (
        "Show the invoice or contract explaining why this payment differs "
        "from the vendor's usual amounts."
    ),
    "isolation_forest_outlier": (
        "Show the business reason this transaction differs from the "
        "engagement's typical pattern across amount, timing and vendor."
    ),
    "hdbscan_noise": (
        "Show the business reason this transaction fits no cohort of " "similar transactions."
    ),
    "rule_engine_severity": (
        "Show the rule that fired does not apply to this transaction "
        "(for example a miscategorised payment type)."
    ),
    "weekend_posting": ("Show the business reason for posting on a weekend."),
    "period_end_posting": ("Show the business reason for posting just before period end."),
    "peer_comparison": (
        "Show the vendor's pricing or contract explains why its payments "
        "run above the engagement's typical payment."
    ),
    "benford_deviation": (
        "Show the population is too small or too uniform for Benford's Law "
        "to apply (for example mostly fixed-price contracts)."
    ),
    "split_payment": ("Show the split payments settle separate invoices or milestones."),
    "vendor_employee_match": (
        "Show the employee and the vendor are different people who "
        "legitimately share an account."
    ),
    "combined_signals": (
        "Show the business context that explains the combination of weak "
        "signals behind this score."
    ),
}


def _money(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _median_decimal(amounts: list[Decimal]) -> Decimal | None:
    if not amounts:
        return None
    ordered = sorted(amounts)
    n = len(ordered)
    if n % 2 == 1:
        return ordered[n // 2]
    return (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def _percentile_rank(amounts: list[Decimal], value: Decimal) -> float | None:
    """Share of the population at or below ``value`` (0–100). ``None`` for an
    empty population — no percentile is invented from nothing."""
    if not amounts:
        return None
    below_or_equal = sum(1 for a in amounts if a <= value)
    return round(100.0 * below_or_equal / len(amounts), 1)


def _months_between(start: date, end: date) -> int:
    """Whole calendar months from ``start`` to ``end`` (0 when end <= start) —
    the same arithmetic ``xero_sync.domain.monitoring.months_between`` uses."""
    if end <= start:
        return 0
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def cost_of_waiting_for_anomaly(
    *, transaction_date: date | None, detected_at: datetime
) -> dict[str, object]:
    """The ACFE-benchmark cost of waiting for one alert: months undetected ×
    $9,900/month. ``transaction_date`` is ``None`` for population-level
    anomalies (Benford) — those carry no per-alert figure, and the response
    says so instead of inventing one."""
    if transaction_date is None:
        return {
            "months_undetected": None,
            "cost_of_waiting_usd": None,
            "basis": (
                ACFE_COST_OF_WAITING_LABEL
                + " No per-alert figure: this anomaly is population-level, "
                "not tied to one transaction."
            ),
        }
    months = _months_between(transaction_date, detected_at.date())
    charged = max(months, 1)
    return {
        "months_undetected": months,
        "cost_of_waiting_usd": str(ACFE_MEDIAN_MONTHLY_LOSS_USD * charged),
        "basis": ACFE_COST_OF_WAITING_LABEL,
    }


def validate_verbalisation(
    text: str, allowed_driver_ids: set[str] | frozenset[str]
) -> tuple[bool, tuple[str, ...]]:
    """Checks an LLM verbalisation against the drivers the engine actually
    produced. Returns ``(True, ())`` when every ``[driver:<id>]`` citation
    names a produced driver, else ``(False, offending_ids)`` — citing a
    driver the engine did not produce is a defect, and a verbalisation that
    fails this check must never be stored or shown. Text with no citations
    at all passes (it claims no drivers) — the deterministic verbaliser
    always cites, so a citation-free LLM text is at least honest about what
    it leans on."""
    cited = _DRIVER_CITATION_RE.findall(text)
    offending = tuple(sorted({c for c in cited if c not in allowed_driver_ids}))
    return (not offending, offending)


def verbalise_explanation(explanation: AnomalyExplanation) -> str:
    """The deterministic verbaliser: the summary plus each driver sentence
    with its ``[driver:<id>]`` citation. No LLM is involved, so this text
    cannot invent a reason — it can only restate the engine's drivers."""
    parts = [explanation.summary]
    for driver in explanation.drivers:
        parts.append(f"{driver.text} [driver:{driver.driver_id}]")
    return " ".join(parts)


def _confidence_and_note(
    *,
    severity: str,
    strong_driver: bool,
    weak_basis: list[str],
) -> tuple[str, str]:
    """Confidence from the severity plus whether any driver is strong
    (|z| ≥ 3, a ≥5× multiple, or a duplicate match). The note says why it
    is not higher — the gaps in ``weak_basis`` are the honest limit, not a
    hedge: a confidence that cannot name its own limit is not a confidence."""
    if strong_driver and severity in ("critical", "high"):
        level = "high"
    elif severity in ("critical", "high") or strong_driver:
        level = "medium"
    else:
        level = "low"
    gaps = "; ".join(weak_basis) if weak_basis else "no gaps identified"
    note = (
        f"Confidence is {level} because the flag rests on "
        f"{'a strong driver' if strong_driver else 'weak-to-moderate drivers'} "
        f"at {severity} severity. It is not higher because: {gaps}."
    )
    return level, note


def build_anomaly_explanation(
    *,
    anomaly: Anomaly,
    transaction: Transaction | None,
    transactions: list[Transaction],
    vendor_context: VendorContext | None,
    ml_reasons: tuple[MlFeatureReason, ...],
    risk_score: RiskScore | None,
    generated_at: datetime,
) -> AnomalyExplanation:
    """Builds the full explanation for one anomaly from engine outputs only.

    ``ml_reasons`` are the top-3 features ``explain_ml_flag`` produced for
    the transaction (empty when there is no transaction — a Benford anomaly
    is population-level). Vendor median / multiple / percentile / peer
    comparison are computed here from the stored population, and weekend /
    period-end posting from the ledger line's own date — all engine or ledger
    facts, never model output."""
    drivers: list[ExplanationDriver] = []
    seen: set[str] = set()

    def add(driver: ExplanationDriver) -> None:
        if driver.driver_id not in seen:
            seen.add(driver.driver_id)
            drivers.append(driver)

    vendor_name = normalized_vendor_name(transaction) if transaction is not None else None
    vendor_amounts: list[Decimal] = []
    if vendor_name is not None:
        vendor_amounts = [
            t.amount for t in transactions if normalized_vendor_name(t) == vendor_name
        ]
    vendor_median = _median_decimal(vendor_amounts)
    engagement_amounts = [t.amount for t in transactions]
    engagement_median = _median_decimal(engagement_amounts)

    amount = transaction.amount if transaction is not None else None
    strong_driver = False

    # --- Rule-engine drivers, from the anomaly's own stored details ---
    details = anomaly.details
    if anomaly.anomaly_type is AnomalyType.DUPLICATE_PAYMENT:
        duplicate_of = details.get("duplicate_of_transaction_id")
        days_apart = details.get("days_apart")
        if duplicate_of is not None and amount is not None:
            strong_driver = True
            add(
                ExplanationDriver(
                    driver_id="duplicate_match",
                    label="Duplicate payment",
                    text=(
                        f"matches an earlier payment of {_money(amount)} to the "
                        f"same vendor"
                        + (f", {days_apart} day(s) apart" if isinstance(days_apart, int) else "")
                    ),
                    evidence={
                        "amount": str(amount),
                        "duplicate_of_transaction_id": str(duplicate_of),
                        "days_apart": days_apart,
                    },
                )
            )
    if anomaly.anomaly_type is AnomalyType.BENFORD_DEVIATION:
        mad = details.get("mean_absolute_deviation")
        sample_size = details.get("sample_size")
        benford_text = "the engagement's leading-digit distribution deviates " "from Benford's Law"
        if mad is not None:
            benford_text += f" (MAD {mad}"
            benford_text += f", n={sample_size})" if sample_size is not None else ")"
        add(
            ExplanationDriver(
                driver_id="benford_deviation",
                label="Benford deviation",
                text=benford_text,
                evidence={
                    "mean_absolute_deviation": mad,
                    "sample_size": sample_size,
                },
            )
        )
    if anomaly.anomaly_type is AnomalyType.SPLIT_PAYMENT:
        add(
            ExplanationDriver(
                driver_id="split_payment",
                label="Split payment",
                text=(
                    "this payment looks like one of several split payments "
                    "staying under an approval threshold"
                ),
                evidence={"amount": str(amount) if amount is not None else None},
            )
        )
    if anomaly.anomaly_type is AnomalyType.VENDOR_EMPLOYEE_MATCH:
        add(
            ExplanationDriver(
                driver_id="vendor_employee_match",
                label="Vendor–employee match",
                text="the vendor shares a bank account with an employee",
                evidence={},
            )
        )

    # --- Vendor-relative numbers, from the stored population ---
    z_score: float | None = None
    multiple: float | None = None
    percentile: float | None = None
    if (
        transaction is not None
        and vendor_context is not None
        and vendor_context.stddev_amount is not None
        and vendor_context.stddev_amount > 0
        and vendor_context.transaction_count >= 3
    ):
        z = float((transaction.amount - vendor_context.mean_amount) / vendor_context.stddev_amount)
        z_score = round(z, 2)
        if abs(z) >= 1.5:
            if abs(z) >= 3.0:
                strong_driver = True
            direction = "above" if z > 0 else "below"
            add(
                ExplanationDriver(
                    driver_id="vendor_amount_zscore",
                    label="Amount vs vendor mean",
                    text=(
                        f"amount {_money(transaction.amount)} is {abs(z):.1f}σ "
                        f"{direction} {vendor_name}'s mean of "
                        f"{_money(vendor_context.mean_amount)} "
                        f"(n={vendor_context.transaction_count})"
                    ),
                    evidence={
                        "amount": str(transaction.amount),
                        "vendor_mean": str(vendor_context.mean_amount),
                        "z_score": z_score,
                        "vendor_transaction_count": vendor_context.transaction_count,
                    },
                )
            )
    if (
        transaction is not None
        and vendor_median is not None
        and vendor_median > 0
        and len(vendor_amounts) >= 2
    ):
        multiple = round(float(transaction.amount / vendor_median), 1)
        if multiple >= 2.0 or multiple <= 0.5:
            if multiple >= 5.0:
                strong_driver = True
            add(
                ExplanationDriver(
                    driver_id="vendor_amount_multiple",
                    label="Amount vs vendor median",
                    text=(
                        f"amount {_money(transaction.amount)} is {multiple}× "
                        f"{vendor_name}'s median payment of "
                        f"{_money(vendor_median)} "
                        f"(n={len(vendor_amounts)})"
                    ),
                    evidence={
                        "amount": str(transaction.amount),
                        "vendor_median": str(vendor_median),
                        "multiple": multiple,
                        "vendor_transaction_count": len(vendor_amounts),
                    },
                )
            )
        percentile = _percentile_rank(vendor_amounts, transaction.amount)
        if percentile is not None and (percentile >= 90.0 or percentile <= 10.0):
            add(
                ExplanationDriver(
                    driver_id="vendor_amount_percentile",
                    label="Percentile within vendor",
                    text=(
                        f"amount sits at the {percentile}th percentile of "
                        f"{vendor_name}'s payments"
                    ),
                    evidence={
                        "percentile": percentile,
                        "vendor_transaction_count": len(vendor_amounts),
                    },
                )
            )

    # --- ML-ensemble drivers, verbatim from explain_ml_flag ---
    for reason in ml_reasons:
        add(
            ExplanationDriver(
                driver_id=reason.feature,
                label=reason.feature.replace("_", " "),
                text=reason.text,
                evidence=dict(reason.evidence),
            )
        )

    # --- Peer comparison: this vendor's median vs the engagement median ---
    peer_multiple: float | None = None
    if vendor_median is not None and engagement_median is not None and engagement_median > 0:
        peer_multiple = round(float(vendor_median / engagement_median), 1)
        if peer_multiple >= 2.0:
            add(
                ExplanationDriver(
                    driver_id="peer_comparison",
                    label="Vendor vs engagement",
                    text=(
                        f"{vendor_name}'s median payment of "
                        f"{_money(vendor_median)} is {peer_multiple}× the "
                        f"engagement's median payment of "
                        f"{_money(engagement_median)}"
                    ),
                    evidence={
                        "vendor_median": str(vendor_median),
                        "engagement_median": str(engagement_median),
                        "peer_multiple": peer_multiple,
                    },
                )
            )

    # --- Ledger facts: when the payment was posted ---
    weekday: str | None = None
    days_before_period_end: int | None = None
    if transaction is not None:
        weekday = transaction.transaction_date.strftime("%A")
        if transaction.transaction_date.weekday() >= 5:
            add(
                ExplanationDriver(
                    driver_id="weekend_posting",
                    label="Weekend posting",
                    text=f"posted on a {weekday}",
                    evidence={"weekday": weekday},
                )
            )
        last_day = calendar.monthrange(
            transaction.transaction_date.year, transaction.transaction_date.month
        )[1]
        days_before_period_end = last_day - transaction.transaction_date.day
        if days_before_period_end <= 3:
            add(
                ExplanationDriver(
                    driver_id="period_end_posting",
                    label="Period-end posting",
                    text=(f"posted {days_before_period_end} day(s) before period end"),
                    evidence={"days_before_period_end": days_before_period_end},
                )
            )

    if not drivers:
        add(
            ExplanationDriver(
                driver_id="combined_signals",
                label="Combined signals",
                text=(
                    "no single feature stands out — the flag comes from the "
                    "combination of weak signals, not one strong one"
                ),
                evidence={},
            )
        )

    # --- Plain-language summary, built only from the drivers above ---
    if transaction is not None and amount is not None:
        vendor_label = vendor_name or "this vendor"
        summary = (
            f"This {_money(amount)} payment to {vendor_label} was flagged "
            f"({anomaly.anomaly_type.value}, {anomaly.severity.value}): "
            + "; ".join(d.text for d in drivers[:3])
            + "."
        )
    else:
        summary = (
            "This population-level flag "
            f"({anomaly.anomaly_type.value}, {anomaly.severity.value}) has no "
            "single transaction attached: " + "; ".join(d.text for d in drivers[:3]) + "."
        )

    numbers: dict[str, object] = {
        "amount": str(amount) if amount is not None else None,
        "vendor_median": str(vendor_median) if vendor_median is not None else None,
        "vendor_mean": (str(vendor_context.mean_amount) if vendor_context is not None else None),
        "vendor_transaction_count": (
            vendor_context.transaction_count if vendor_context is not None else None
        ),
        "multiple_vs_vendor_median": multiple,
        "z_score": z_score,
        "percentile_within_vendor": percentile,
        "engagement_median": (str(engagement_median) if engagement_median is not None else None),
        "peer_multiple_vs_engagement_median": peer_multiple,
        "weekday": weekday,
        "days_before_period_end": days_before_period_end,
        "risk_score": str(risk_score.score) if risk_score is not None else None,
        "risk_score_version": (risk_score.score_version if risk_score is not None else None),
    }

    source_links: list[ExplanationSourceLink] = []
    if transaction is not None:
        source_links.append(
            ExplanationSourceLink(
                kind="transaction",
                subject_id=transaction.id,
                label=(
                    f"Ledger line: {_money(transaction.amount)} to "
                    f"{vendor_name or 'unknown vendor'} on "
                    f"{transaction.transaction_date.isoformat()}"
                ),
            )
        )
        duplicate_of = details.get("duplicate_of_transaction_id")
        if duplicate_of is not None:
            source_links.append(
                ExplanationSourceLink(
                    kind="transaction",
                    subject_id=str(duplicate_of),
                    label="Matched earlier payment (same vendor, same amount)",
                )
            )
    if risk_score is not None:
        source_links.append(
            ExplanationSourceLink(
                kind="risk_score",
                subject_id=risk_score.id,
                label=(
                    f"Stored risk score {risk_score.score} " f"(version {risk_score.score_version})"
                ),
            )
        )

    counter_evidence = tuple(
        dict.fromkeys(
            _COUNTER_EVIDENCE[d.driver_id] for d in drivers if d.driver_id in _COUNTER_EVIDENCE
        )
    )[:3]
    if not counter_evidence:
        counter_evidence = ("Show the business context that explains why this flag fired.",)

    weak_basis: list[str] = []
    if vendor_context is not None and vendor_context.transaction_count < 5:
        weak_basis.append(
            "the vendor median rests on only " f"{vendor_context.transaction_count} payment(s)"
        )
    if risk_score is None:
        weak_basis.append("no risk score has been computed for this transaction")
    weak_basis.append("no source document is linked to this anomaly yet")
    if not strong_driver:
        weak_basis.append("no single driver is strong on its own")
    confidence, confidence_note = _confidence_and_note(
        severity=anomaly.severity.value,
        strong_driver=strong_driver,
        weak_basis=weak_basis,
    )

    return AnomalyExplanation(
        anomaly_id=anomaly.id,
        engagement_id=anomaly.engagement_id,
        anomaly_type=anomaly.anomaly_type,
        severity=anomaly.severity,
        status=anomaly.status,
        transaction_id=anomaly.transaction_id,
        summary=summary,
        drivers=tuple(drivers),
        numbers=numbers,
        source_links=tuple(source_links),
        counter_evidence=counter_evidence,
        confidence=confidence,
        confidence_note=confidence_note,
        cost_of_waiting=cost_of_waiting_for_anomaly(
            transaction_date=(transaction.transaction_date if transaction is not None else None),
            detected_at=anomaly.detected_at,
        ),
        generated_at=generated_at,
    )
