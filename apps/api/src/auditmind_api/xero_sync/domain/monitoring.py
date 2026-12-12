"""Continuous-monitoring rules — the ACFE yardstick and the alert-fatigue
controls, as pure functions.

ACFE figures are from *Occupational Fraud 2024: A Report to the Nations*
(1,921 cases, 138 countries): median fraud duration **12 months**,
**$9,900/month**, median loss $145,000 per case ($141,000 for organisations
under 100 employees). ACFE is a survey of *investigated* cases, not a
population sample — every figure this module produces is labelled a benchmark,
never a prediction (see ``COST_OF_WAITING_LABEL``).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

ACFE_MEDIAN_MONTHS_UNDETECTED = 12
ACFE_MEDIAN_MONTHLY_LOSS_USD = Decimal("9900")
ACFE_MEDIAN_LOSS_USD = Decimal("145000")
ACFE_SMALL_FIRM_MEDIAN_LOSS_USD = Decimal("141000")

COST_OF_WAITING_LABEL = (
    "ACFE 2024 benchmark — median fraud runs 12 months undetected at "
    "$9,900/month. Illustrative benchmark, not a prediction for this client."
)

#: The weekly digest shows at most this many exceptions; the rest are counted
#: as overflow, not hidden and not emailed one by one.
DIGEST_MAX_ITEMS = 25

#: Severity order for the risk-ranked queue (lower sorts first).
SEVERITY_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}


def months_between(start: date, end: date) -> int:
    """Whole calendar months from ``start`` to ``end`` (0 when end <= start).
    Used for "how long has this transaction been sitting undetected"."""
    if end <= start:
        return 0
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if end.day < start.day:
        months -= 1
    return max(months, 0)


def cost_of_waiting_usd(*, months_undetected: int) -> Decimal:
    """ACFE-benchmark cost of waiting: months undetected × $9,900/month.
    At least one month is charged — an exception found today still cost the
    month it ran in."""
    months = max(months_undetected, 1)
    return ACFE_MEDIAN_MONTHLY_LOSS_USD * months


def cost_of_waiting_for_transaction(
    *, transaction_date: date, detected_at: datetime
) -> dict[str, object]:
    """The cost-of-waiting figure for one alert, with its inputs attached so
    a reviewer can check the arithmetic instead of trusting the number."""
    months = months_between(transaction_date, detected_at.date())
    return {
        "months_undetected": months,
        "cost_of_waiting_usd": str(cost_of_waiting_usd(months_undetected=months)),
        "basis": COST_OF_WAITING_LABEL,
    }


def severity_rank(severity: str) -> int:
    """Unknown severities sort last — a flag with no severity is never
    promoted above a ranked one by accident."""
    return SEVERITY_RANK.get(severity.lower(), len(SEVERITY_RANK))


def rank_queue(items: list[dict[str, object]]) -> list[dict[str, object]]:
    """Risk-ranked queue order: severity first, then oldest detection first
    (the longest-waiting exception is the most expensive one)."""
    return sorted(
        items,
        key=lambda item: (
            severity_rank(str(item.get("severity", ""))),
            str(item.get("detected_at", "")),
        ),
    )


def digest_overflow(*, total_open: int, shown: int) -> int:
    return max(total_open - shown, 0)


def dedupe_key(*, anomaly_type: str, transaction_id: str | None) -> str:
    """The identity of an exception for alert-fatigue dedupe: same rule, same
    transaction = the same exception, however many scans re-raise it."""
    return f"{anomaly_type}:{transaction_id or 'population'}"
