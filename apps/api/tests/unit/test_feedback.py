"""Unit tests for the feedback loop — dispositions into threshold suggestions.

The loop's contract: suggestions are proposals, never silent auto-tuning. A
suggestion only points in a direction with at least 5 decided anomalies, and
rules with no tunable threshold never get a numeric proposal.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from auditmind_api.risk.application.feedback import (
    suggest_thresholds,
    summarize_feedback,
)
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
)


def _anomaly(*, rule: AnomalyType, status: AnomalyStatus) -> Anomaly:
    return Anomaly(
        id=str(uuid.uuid4()),
        engagement_id="eng-1",
        anomaly_type=rule,
        severity=AnomalySeverity.MEDIUM,
        status=status,
        detected_at=datetime.now(),
    )


def test_summarize_feedback_counts_decided_and_open() -> None:
    anomalies = [
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.TRUE_POSITIVE),
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.FALSE_POSITIVE),
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.FALSE_POSITIVE),
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.OPEN),
    ]

    [entry] = summarize_feedback(anomalies)

    assert entry.rule == "threshold_structuring"
    assert entry.total == 4
    assert entry.confirmed == 1
    assert entry.dismissed == 2
    assert entry.still_open == 1
    assert entry.decided == 3
    assert entry.false_positive_rate == round(2 / 3, 4)


def test_summarize_feedback_reports_null_fp_rate_with_no_decisions() -> None:
    anomalies = [_anomaly(rule=AnomalyType.DUPLICATE_PAYMENT, status=AnomalyStatus.OPEN)]

    [entry] = summarize_feedback(anomalies)

    assert entry.false_positive_rate is None


def test_high_fp_rate_suggests_tightening() -> None:
    anomalies = [
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.FALSE_POSITIVE)
        for _ in range(5)
    ] + [_anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.TRUE_POSITIVE)]

    feedback = summarize_feedback(anomalies)
    [suggestion] = suggest_thresholds(feedback)

    assert suggestion.rule == "threshold_structuring"
    assert suggestion.parameter == "structuring_floor_pct"
    assert suggestion.current_value == 0.95
    assert suggestion.suggested_value == 0.98
    assert suggestion.status == "suggested"
    assert suggestion.requires_human_approval is True


def test_low_fp_rate_suggests_loosening() -> None:
    anomalies = [
        _anomaly(rule=AnomalyType.DUPLICATE_PAYMENT, status=AnomalyStatus.TRUE_POSITIVE)
        for _ in range(6)
    ]

    feedback = summarize_feedback(anomalies)
    [suggestion] = suggest_thresholds(feedback)

    assert suggestion.parameter == "date_proximity_days"
    assert suggestion.suggested_value == 7


def test_fewer_than_five_decisions_suggests_nothing() -> None:
    anomalies = [
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.FALSE_POSITIVE)
        for _ in range(4)
    ]

    feedback = summarize_feedback(anomalies)
    [suggestion] = suggest_thresholds(feedback)

    assert suggestion.suggested_value is None
    assert "fewer than 5" in suggestion.rationale.lower()


def test_untunable_rules_never_get_a_numeric_proposal() -> None:
    anomalies = [
        _anomaly(rule=AnomalyType.ROUND_DOLLAR, status=AnomalyStatus.FALSE_POSITIVE)
        for _ in range(6)
    ]

    feedback = summarize_feedback(anomalies)
    [suggestion] = suggest_thresholds(feedback)

    assert suggestion.parameter is None
    assert suggestion.suggested_value is None


def test_suggestion_honours_approved_current_value() -> None:
    anomalies = [
        _anomaly(rule=AnomalyType.THRESHOLD_STRUCTURING, status=AnomalyStatus.FALSE_POSITIVE)
        for _ in range(5)
    ]
    feedback = summarize_feedback(anomalies)

    [suggestion] = suggest_thresholds(
        feedback,
        current_configs={"threshold_structuring": {"structuring_floor_pct": 0.98}},
    )

    assert suggestion.current_value == 0.98
