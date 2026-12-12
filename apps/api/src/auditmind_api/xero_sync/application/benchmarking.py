"""ACFE benchmarking (Wave 8, research report Q2h) — pure functions.

Productises the ACFE 2024 figures (*Occupational Fraud 2024: A Report to
the Nations*, 1,921 cases, 138 countries, >$3.1bn total) as an engagement
benchmarking view: "firms like this client lose $X; your client's risk
profile is Y vs the ACFE median; these 3 schemes are most common".

The caveat is load-bearing and is attached to every derived number:
**ACFE is a survey of investigated cases, not a population sample** — so
every figure here is a *benchmark*, never a prediction for this client.
Two honest limits are built in, not documented away:

* ACFE 2024 does not publish per-industry scheme rates, so the scheme
  ranking is the ACFE *overall* ranking (asset misappropriation 89%,
  corruption 48%, financial-statement fraud 5%), labelled as such. The
  ``industry`` input is recorded as the client's context and echoed back;
  it never changes a number, because no published number exists for it
  to change.
* Size changes one number only: organisations under 100 employees have
  their own ACFE median ($141,000 vs the $145,000 overall median). An
  employee count under 100 selects that band when no explicit size band
  is given.
"""

from __future__ import annotations

from decimal import Decimal

from auditmind_api.xero_sync.domain.monitoring import (
    ACFE_MEDIAN_LOSS_USD,
    ACFE_MEDIAN_MONTHLY_LOSS_USD,
    ACFE_MEDIAN_MONTHS_UNDETECTED,
    ACFE_SMALL_FIRM_MEDIAN_LOSS_USD,
    COST_OF_WAITING_LABEL,
)

#: The caveat, attached to every derived number in every response.
ACFE_BENCHMARK_CAVEAT = (
    "ACFE 2024 benchmark (Occupational Fraud 2024: A Report to the Nations, "
    "1,921 investigated cases, 138 countries). ACFE is a survey of "
    "investigated cases, not a population sample — every figure here is a "
    "benchmark for comparison, never a prediction for this client."
)

#: Organisations lose 5% of revenue a year to fraud (ACFE 2024).
ACFE_REVENUE_LOSS_FRACTION = Decimal("0.05")

#: The three schemes, ranked by ACFE case frequency (overall, not
#: industry-specific — see the module docstring). Percentages sum past 100%
#: because one case can involve several schemes.
ACFE_SCHEMES: tuple[dict[str, object], ...] = (
    {
        "scheme": "asset_misappropriation",
        "label": "Asset misappropriation",
        "case_share_pct": 89,
        "median_loss_usd": "120000",
        "basis": ACFE_BENCHMARK_CAVEAT,
    },
    {
        "scheme": "corruption",
        "label": "Corruption",
        "case_share_pct": 48,
        "median_loss_usd": "200000",
        "basis": ACFE_BENCHMARK_CAVEAT,
    },
    {
        "scheme": "financial_statement_fraud",
        "label": "Financial-statement fraud",
        "case_share_pct": 5,
        "median_loss_usd": "766000",
        "basis": ACFE_BENCHMARK_CAVEAT,
    },
)

#: How fraud is detected (ACFE 2024) — the mix the client's own detection
#: posture is compared against.
ACFE_DETECTION_MIX: tuple[dict[str, object], ...] = (
    {"method": "tips", "label": "Tips", "share_pct": 43, "basis": ACFE_BENCHMARK_CAVEAT},
    {
        "method": "internal_audit",
        "label": "Internal audit",
        "share_pct": 14,
        "basis": ACFE_BENCHMARK_CAVEAT,
    },
    {
        "method": "external_audit",
        "label": "External audit",
        "share_pct": 3,
        "basis": ACFE_BENCHMARK_CAVEAT,
    },
)

#: Size bands the benchmarking view accepts. ``unknown`` falls back to the
#: overall median; an employee count under 100 selects ``under_100``.
SIZE_BANDS: tuple[str, ...] = ("under_100", "100_to_999", "1000_plus", "unknown")

_SIZE_BAND_MEDIAN_LOSS: dict[str, Decimal] = {
    "under_100": ACFE_SMALL_FIRM_MEDIAN_LOSS_USD,
    "100_to_999": ACFE_MEDIAN_LOSS_USD,
    "1000_plus": ACFE_MEDIAN_LOSS_USD,
    "unknown": ACFE_MEDIAN_LOSS_USD,
}


def resolve_size_band(*, size_band: str, employee_count: int | None) -> str:
    """The effective size band: an explicit band wins; otherwise an employee
    count under 100 selects the small-firm band (whose ACFE median is
    $141,000, nearly the same loss on a far smaller base)."""
    if size_band != "unknown":
        return size_band
    if employee_count is not None and employee_count < 100:
        return "under_100"
    return "unknown"


def benchmark_profile(
    *,
    industry: str | None = None,
    size_band: str = "unknown",
    annual_revenue_usd: Decimal | None = None,
    employee_count: int | None = None,
) -> dict[str, object]:
    """The ACFE benchmark for a client of this size (and, when supplied,
    revenue). Every derived number carries the caveat in its ``basis``."""
    effective_band = resolve_size_band(size_band=size_band, employee_count=employee_count)
    median_loss = _SIZE_BAND_MEDIAN_LOSS[effective_band]
    return {
        "industry": industry,
        "size_band": effective_band,
        "size_band_requested": size_band,
        "employee_count": employee_count,
        "median_loss_usd": str(median_loss),
        "median_loss_basis": ACFE_BENCHMARK_CAVEAT,
        "median_months_undetected": ACFE_MEDIAN_MONTHS_UNDETECTED,
        "median_monthly_loss_usd": str(ACFE_MEDIAN_MONTHLY_LOSS_USD),
        "monthly_loss_basis": ACFE_BENCHMARK_CAVEAT,
        "annual_revenue_usd": (str(annual_revenue_usd) if annual_revenue_usd is not None else None),
        "revenue_at_risk_usd": (
            str(annual_revenue_usd * ACFE_REVENUE_LOSS_FRACTION)
            if annual_revenue_usd is not None
            else None
        ),
        "revenue_at_risk_basis": (
            "ACFE 2024: organisations lose 5% of revenue a year to fraud. " + ACFE_BENCHMARK_CAVEAT
            if annual_revenue_usd is not None
            else None
        ),
        "schemes_ranked": [dict(scheme) for scheme in ACFE_SCHEMES],
        "schemes_basis": (
            "Ranked by ACFE 2024 case frequency overall — ACFE does not "
            "publish per-industry scheme rates, so this ranking is the same "
            "for every industry. " + ACFE_BENCHMARK_CAVEAT
        ),
        "detection_mix": [dict(row) for row in ACFE_DETECTION_MIX],
        "caveat": ACFE_BENCHMARK_CAVEAT,
    }


def benchmark_for_engagement(
    *,
    alerts: list[dict[str, object]],
    industry: str | None = None,
    size_band: str = "unknown",
    annual_revenue_usd: Decimal | None = None,
    employee_count: int | None = None,
) -> dict[str, object]:
    """The benchmarking view for one engagement: the ACFE profile plus this
    engagement's own open alerts measured against it. ``alerts`` are the
    exception-queue items (each with a ``cost_of_waiting`` dict from the
    Wave 2 figure, or ``None`` when the alert has none). The comparison is
    deliberately narrow — open-alert counts and benchmark cost of waiting
    against the ACFE median loss — because those are the two things the
    engagement's own data can actually say."""
    profile = benchmark_profile(
        industry=industry,
        size_band=size_band,
        annual_revenue_usd=annual_revenue_usd,
        employee_count=employee_count,
    )
    by_severity: dict[str, int] = {}
    total_cost = Decimal("0")
    max_cost = Decimal("0")
    costed_alerts = 0
    for alert in alerts:
        severity = str(alert.get("severity", "unknown"))
        by_severity[severity] = by_severity.get(severity, 0) + 1
        cost = alert.get("cost_of_waiting")
        if isinstance(cost, dict):
            usd = cost.get("cost_of_waiting_usd")
            if usd is not None:
                amount = Decimal(str(usd))
                total_cost += amount
                max_cost = max(max_cost, amount)
                costed_alerts += 1
    median_loss = Decimal(str(profile["median_loss_usd"]))
    return {
        **profile,
        "open_alerts": len(alerts),
        "open_alerts_by_severity": by_severity,
        "total_cost_of_waiting_usd": str(total_cost),
        "max_single_cost_of_waiting_usd": str(max_cost),
        "alerts_with_cost_of_waiting": costed_alerts,
        "cost_of_waiting_basis": COST_OF_WAITING_LABEL,
        "client_vs_acfe_median": (
            "This engagement's open alerts already carry "
            f"${total_cost:,.2f} of benchmark cost of waiting, against the "
            f"ACFE median loss of ${median_loss:,.2f} per case. "
            "A benchmark comparison, not a prediction: the cost of waiting "
            "is months undetected × $9,900/month on open alerts only."
            if alerts
            else "No open monitoring alerts — nothing to compare against "
            "the ACFE median yet. The benchmark figures above still apply "
            "as the yardstick for the next alert."
        ),
    }
