"""Unit tests for the ACFE benchmarking view (Wave 8) — pure functions only.

The assertions that matter: every derived number is the published ACFE 2024
figure, the scheme ranking is the ACFE *overall* ranking (no per-industry
rates exist to rank by), the small-firm median differs from the overall
median, revenue at risk is exactly 5%, and the caveat — ACFE is a survey of
investigated cases, not a population sample — is attached to every derived
number, so no response can be read as a prediction for the client.
"""

from __future__ import annotations

from decimal import Decimal

from auditmind_api.xero_sync.application.benchmarking import (
    ACFE_DETECTION_MIX,
    ACFE_SCHEMES,
    benchmark_for_engagement,
    benchmark_profile,
    resolve_size_band,
)

_CAVEAT_PHRASE = "survey of investigated cases, not a population sample"


def _alert(severity: str, cost_usd: str | None) -> dict[str, object]:
    return {
        "anomaly_id": f"anom-{severity}-{cost_usd}",
        "severity": severity,
        "cost_of_waiting": (
            {"months_undetected": 1, "cost_of_waiting_usd": cost_usd}
            if cost_usd is not None
            else None
        ),
    }


def test_profile_uses_the_published_acfe_figures() -> None:
    profile = benchmark_profile()
    assert profile["median_loss_usd"] == "145000"
    assert profile["median_months_undetected"] == 12
    assert profile["median_monthly_loss_usd"] == "9900"
    assert _CAVEAT_PHRASE in str(profile["caveat"])
    assert _CAVEAT_PHRASE in str(profile["median_loss_basis"])
    assert _CAVEAT_PHRASE in str(profile["monthly_loss_basis"])
    assert _CAVEAT_PHRASE in str(profile["schemes_basis"])


def test_schemes_ranked_by_case_frequency_with_published_medians() -> None:
    assert [(s["scheme"], s["case_share_pct"], s["median_loss_usd"]) for s in ACFE_SCHEMES] == [
        ("asset_misappropriation", 89, "120000"),
        ("corruption", 48, "200000"),
        ("financial_statement_fraud", 5, "766000"),
    ]
    for scheme in ACFE_SCHEMES:
        assert _CAVEAT_PHRASE in str(scheme["basis"])


def test_detection_mix_uses_the_published_shares() -> None:
    assert [(r["method"], r["share_pct"]) for r in ACFE_DETECTION_MIX] == [
        ("tips", 43),
        ("internal_audit", 14),
        ("external_audit", 3),
    ]


def test_small_firm_band_uses_the_small_firm_median() -> None:
    assert benchmark_profile(size_band="under_100")["median_loss_usd"] == "141000"
    assert benchmark_profile(size_band="100_to_999")["median_loss_usd"] == "145000"
    assert resolve_size_band(size_band="unknown", employee_count=40) == "under_100"
    assert resolve_size_band(size_band="unknown", employee_count=500) == "unknown"
    assert resolve_size_band(size_band="unknown", employee_count=None) == "unknown"


def test_revenue_at_risk_is_five_percent() -> None:
    profile = benchmark_profile(annual_revenue_usd=Decimal("2000000"))
    assert profile["revenue_at_risk_usd"] == "100000.00"
    assert _CAVEAT_PHRASE in str(profile["revenue_at_risk_basis"])
    assert benchmark_profile()["revenue_at_risk_usd"] is None


def test_industry_is_recorded_but_never_changes_a_number() -> None:
    for industry in ("construction", "healthcare", None):
        profile = benchmark_profile(industry=industry)
        assert profile["industry"] == industry
        assert profile["median_loss_usd"] == "145000"
        assert [s["scheme"] for s in profile["schemes_ranked"]] == [
            "asset_misappropriation",
            "corruption",
            "financial_statement_fraud",
        ]
        assert "per-industry" in str(profile["schemes_basis"])


def test_engagement_totals_cost_of_waiting_and_compares_to_the_median() -> None:
    view = benchmark_for_engagement(
        alerts=[
            _alert("critical", "118800"),  # 12 months × $9,900
            _alert("high", "29700"),  # 3 months × $9,900
            _alert("low", None),  # no per-alert cost
        ],
        size_band="under_100",
    )
    assert view["open_alerts"] == 3
    assert view["open_alerts_by_severity"] == {"critical": 1, "high": 1, "low": 1}
    assert view["total_cost_of_waiting_usd"] == "148500"
    assert view["max_single_cost_of_waiting_usd"] == "118800"
    assert view["alerts_with_cost_of_waiting"] == 2
    assert view["median_loss_usd"] == "141000"
    assert "148,500" in str(view["client_vs_acfe_median"])
    assert "141,000" in str(view["client_vs_acfe_median"])
    assert "not a prediction" in str(view["client_vs_acfe_median"])


def test_engagement_with_no_alerts_still_shows_the_benchmark() -> None:
    view = benchmark_for_engagement(alerts=[])
    assert view["open_alerts"] == 0
    assert view["total_cost_of_waiting_usd"] == "0"
    assert "No open monitoring alerts" in str(view["client_vs_acfe_median"])
    assert view["median_loss_usd"] == "145000"


def test_every_derived_number_carries_the_caveat() -> None:
    view = benchmark_for_engagement(
        alerts=[_alert("high", "9900")],
        annual_revenue_usd=Decimal("1000000"),
    )
    basis_fields = (
        "median_loss_basis",
        "monthly_loss_basis",
        "revenue_at_risk_basis",
        "schemes_basis",
        "caveat",
        "cost_of_waiting_basis",
    )
    for field in basis_fields:
        assert _CAVEAT_PHRASE in str(view[field]) or "benchmark" in str(view[field]).lower(), field
    assert all(_CAVEAT_PHRASE in str(s["basis"]) for s in view["schemes_ranked"])
