"""The auditor-feedback loop — dispositions feed back into thresholds, by suggestion,
never by silent auto-tuning.

Every anomaly disposition (confirm = true positive, dismiss = false positive, with
the auditor's reason) is already recorded on the anomaly and in the audit trail.
This module turns those dispositions into two things:

1. **Per-rule feedback** — confirmed / dismissed / still-open counts and the
   false-positive rate among *decided* anomalies, per rule. A rule nobody has
   reviewed yet reports "no dispositions yet", never a 0% that would read as
   "reviewers agree with every flag".
2. **Threshold suggestions** — when a rule's decided false-positive rate is high
   (>= 50% with at least 5 decided anomalies), a concrete suggestion to tighten
   the rule (raise the structuring floor, narrow the duplicate window, shorten
   the split window); when it is very low (<= 10% with at least 5 decided), a
   suggestion to loosen it. With fewer than 5 decided anomalies the suggestion
   is "insufficient data" — five is the smallest sample a direction can be read
   from without pretending to statistics.

A suggestion is a *proposal*, not a change: it carries
``status: "suggested"`` and ``requires_human_approval: true``. Nothing here
writes a threshold. Approval happens through
``RiskService.approve_threshold_suggestion`` — a human act, audit-logged, that
writes the approved value into the rule-config store
(``risk.rule_configs``), which the next scan and standing eval then honour.
Thresholds never auto-adjust: a rule that quietly retuned itself after a
dismissal would be unauditable, and an auditor who dismissed a flag must be
able to trust the next scan still runs the rule they approved.
"""

from __future__ import annotations

from dataclasses import dataclass

from auditmind_api.risk.domain.entities import (
    RULE_CONFIG_DEFAULTS,
    Anomaly,
    AnomalyStatus,
    AnomalyType,
)

#: Minimum decided anomalies before a suggestion may point in a direction.
_MIN_DECISIONS_FOR_SUGGESTION = 5
#: Decided false-positive rate at or above which a rule is tightened.
_HIGH_FP_RATE = 0.5
#: Decided false-positive rate at or below which a rule is loosened.
_LOW_FP_RATE = 0.1

#: Which rules have a tunable parameter, and how the suggestion moves it.
#: ``parameter`` is the rule-config key; ``tighten``/``loosen`` are the
#: suggested values. Benford (population-level), round-dollar (definitional)
#: and vendor-employee match (exact account match) have no tunable threshold —
#: their suggestions are always "none".
_TUNABLE: dict[str, dict[str, object]] = {
    "threshold_structuring": {
        "parameter": "structuring_floor_pct",
        "current": 0.95,
        "tighten": 0.98,
        "loosen": 0.92,
        "tighten_rationale": (
            "Raise the structuring floor from 95% to 98% of the threshold, so "
            "only amounts in the top 2% below the threshold are flagged."
        ),
        "loosen_rationale": (
            "Lower the structuring floor from 95% to 92% of the threshold, so "
            "amounts further below the threshold are flagged too."
        ),
    },
    "duplicate_payment": {
        "parameter": "date_proximity_days",
        "current": 3,
        "tighten": 2,
        "loosen": 7,
        "tighten_rationale": (
            "Narrow the duplicate window from 3 days to 2, so only same-week "
            "re-payments are flagged."
        ),
        "loosen_rationale": (
            "Widen the duplicate window from 3 days to 7, so re-payments up to "
            "a week apart are flagged too."
        ),
    },
    "split_payment": {
        "parameter": "window_days",
        "current": 14,
        "tighten": 7,
        "loosen": 21,
        "tighten_rationale": (
            "Shorten the split window from 14 days to 7, so only payments inside "
            "one week combine into a split flag."
        ),
        "loosen_rationale": (
            "Lengthen the split window from 14 days to 21, so payments across "
            "three weeks combine into a split flag."
        ),
    },
}


@dataclass(frozen=True)
class RuleFeedback:
    """One rule's disposition record: what reviewers decided about its flags."""

    rule: str
    total: int
    confirmed: int
    dismissed: int
    still_open: int
    decided: int
    false_positive_rate: float | None


@dataclass(frozen=True)
class ThresholdSuggestion:
    """One proposed threshold change. ``suggested_value`` is None when there is
    no change to propose (insufficient data, or the rule has no tunable
    parameter) — the suggestion then says so, rather than proposing a number
    with no basis."""

    rule: str
    parameter: str | None
    current_value: object
    suggested_value: object | None
    rationale: str
    basis: str
    status: str = "suggested"
    requires_human_approval: bool = True


def summarize_feedback(anomalies: list[Anomaly]) -> list[RuleFeedback]:
    """Per-rule disposition counts over the given anomalies (any engagement's
    list — the caller scopes it). Rules with no anomalies at all are omitted;
    a rule whose flags are all still open reports a null false-positive rate."""
    by_rule: dict[str, list[Anomaly]] = {}
    for anomaly in anomalies:
        by_rule.setdefault(anomaly.anomaly_type.value, []).append(anomaly)
    feedback: list[RuleFeedback] = []
    for rule in sorted(by_rule):
        group = by_rule[rule]
        confirmed = sum(1 for a in group if a.status == AnomalyStatus.TRUE_POSITIVE)
        dismissed = sum(1 for a in group if a.status == AnomalyStatus.FALSE_POSITIVE)
        decided = confirmed + dismissed
        feedback.append(
            RuleFeedback(
                rule=rule,
                total=len(group),
                confirmed=confirmed,
                dismissed=dismissed,
                still_open=sum(1 for a in group if a.status == AnomalyStatus.OPEN),
                decided=decided,
                false_positive_rate=(round(dismissed / decided, 4) if decided else None),
            )
        )
    return feedback


def suggest_thresholds(
    feedback: list[RuleFeedback],
    *,
    current_configs: dict[str, dict[str, object]] | None = None,
) -> list[ThresholdSuggestion]:
    """One suggestion per rule in the feedback summary. ``current_configs`` is
    the live rule-config store (rule -> overridden keys); without it the
    engine defaults in ``RULE_CONFIG_DEFAULTS`` are the current values."""
    suggestions: list[ThresholdSuggestion] = []
    for entry in feedback:
        tunable = _TUNABLE.get(entry.rule)
        if tunable is None:
            suggestions.append(
                ThresholdSuggestion(
                    rule=entry.rule,
                    parameter=None,
                    current_value=None,
                    suggested_value=None,
                    rationale=(
                        "This rule has no tunable threshold — Benford is "
                        "population-level, round-dollar is definitional, and "
                        "vendor-employee matching is an exact account match — "
                        "so no threshold change is proposed."
                        if entry.rule
                        in (
                            AnomalyType.BENFORD_DEVIATION.value,
                            AnomalyType.ROUND_DOLLAR.value,
                            AnomalyType.VENDOR_EMPLOYEE_MATCH.value,
                        )
                        else "This rule has no tunable threshold."
                    ),
                    basis=f"{entry.decided} decided anomalies.",
                )
            )
            continue
        parameter = str(tunable["parameter"])
        current = _current_value(entry.rule, parameter, current_configs)
        basis = (
            f"{entry.decided} decided anomalies, "
            f"false-positive rate "
            f"{entry.false_positive_rate if entry.false_positive_rate is not None else 'unknown'}."
        )
        if entry.decided < _MIN_DECISIONS_FOR_SUGGESTION:
            suggestions.append(
                ThresholdSuggestion(
                    rule=entry.rule,
                    parameter=parameter,
                    current_value=current,
                    suggested_value=None,
                    rationale=(
                        "Fewer than 5 decided anomalies — too little reviewer "
                        "evidence to move the threshold in either direction."
                    ),
                    basis=basis,
                )
            )
        elif entry.false_positive_rate is not None and entry.false_positive_rate >= _HIGH_FP_RATE:
            suggestions.append(
                ThresholdSuggestion(
                    rule=entry.rule,
                    parameter=parameter,
                    current_value=current,
                    suggested_value=tunable["tighten"],
                    rationale=str(tunable["tighten_rationale"]),
                    basis=basis,
                )
            )
        elif entry.false_positive_rate is not None and entry.false_positive_rate <= _LOW_FP_RATE:
            suggestions.append(
                ThresholdSuggestion(
                    rule=entry.rule,
                    parameter=parameter,
                    current_value=current,
                    suggested_value=tunable["loosen"],
                    rationale=str(tunable["loosen_rationale"]),
                    basis=basis,
                )
            )
        else:
            suggestions.append(
                ThresholdSuggestion(
                    rule=entry.rule,
                    parameter=parameter,
                    current_value=current,
                    suggested_value=None,
                    rationale=(
                        "False-positive rate is in the middle range — no "
                        "threshold change is indicated."
                    ),
                    basis=basis,
                )
            )
    return suggestions


def _current_value(
    rule: str, parameter: str, current_configs: dict[str, dict[str, object]] | None
) -> object:
    if current_configs is not None:
        override = current_configs.get(rule, {}).get(parameter)
        if override is not None:
            return override
    defaults = RULE_CONFIG_DEFAULTS.get(rule, {})
    return defaults.get(parameter)
