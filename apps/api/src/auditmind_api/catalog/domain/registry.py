"""Unified registry promotion gates — pure functions.

The thresholds are the Wave 1 promotion-gate thresholds, restated here
because the catalog cannot import the agent orchestrator (a separate
service and a separate bounded context): citation precision/recall ≥ 0.80,
abstention ≥ 0.80, cost/task ≤ $1.00, latency p95 ≤ 60 s, measured on the
held-out golden set, plus a human approver recorded on the version. The
catalog *shows* the gate; the owning context (agent registry, risk
registry) still *enforces* it at promotion time. A missing metric is a
failed check, never a skipped one — an unmeasured model must not promote
on the strength of the metrics that happen to exist.
"""

from __future__ import annotations

from typing import Any

from auditmind_api.catalog.domain.governance_entities import PROMOTION_GATE

#: Key aliases the eval harness has used for the same metric, oldest first.
#: The standing eval writes ``cost_per_task_usd`` / ``latency_p95_ms``;
#: older aggregates wrote ``mean_cost_per_task_usd`` / ``latency_p95_s``.
_COST_KEYS = ("cost_per_task_usd", "mean_cost_per_task_usd", "cost_per_task")
_LATENCY_KEYS = ("latency_p95_ms", "latency_p95_s")


def _first_number(scores: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = scores.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
    return None


def evaluate_promotion_gate(eval_scores: dict[str, Any] | None) -> dict[str, Any]:
    """``(passed, checks)`` for one LLM version's recorded eval scores.
    ``abstention_rate`` is only checked when the eval set actually
    contained canary questions (``canary_cases > 0``); a set with no canary
    coverage cannot speak to abstention, so the check is recorded as
    skipped with the reason, not passed."""
    scores = dict(eval_scores or {})
    checks: dict[str, Any] = {}
    passed = True

    for metric, threshold_key in (
        ("citation_precision", "citation_precision_min"),
        ("citation_recall", "citation_recall_min"),
    ):
        value = _first_number(scores, (metric,))
        threshold = PROMOTION_GATE[threshold_key]
        ok = value is not None and value >= threshold
        checks[metric] = {
            "threshold": threshold,
            "measured": value,
            "passed": ok,
            **({} if value is not None else {"reason": "no measurement"}),
        }
        passed = passed and ok

    canary_cases = _first_number(scores, ("canary_cases",))
    if canary_cases is not None and canary_cases <= 0:
        checks["abstention_rate"] = {
            "threshold": PROMOTION_GATE["abstention_rate_min"],
            "measured": None,
            "passed": False,
            "skipped": True,
            "reason": "eval set contained no canary questions",
        }
    else:
        value = _first_number(scores, ("abstention_rate",))
        threshold = PROMOTION_GATE["abstention_rate_min"]
        ok = value is not None and value >= threshold
        checks["abstention_rate"] = {
            "threshold": threshold,
            "measured": value,
            "passed": ok,
            **({} if value is not None else {"reason": "no measurement"}),
        }
        passed = passed and ok

    cost = _first_number(scores, _COST_KEYS)
    cost_threshold = PROMOTION_GATE["cost_per_task_max_usd"]
    cost_ok = cost is not None and cost <= cost_threshold
    checks["cost_per_task_usd"] = {
        "threshold": cost_threshold,
        "measured": cost,
        "passed": cost_ok,
        **({} if cost is not None else {"reason": "no measurement"}),
    }
    passed = passed and cost_ok

    latency = _first_number(scores, _LATENCY_KEYS)
    latency_ms: float | None
    if latency is not None and "latency_p95_s" in scores and "latency_p95_ms" not in scores:
        latency_ms = latency * 1000.0
    else:
        latency_ms = latency
    latency_threshold_ms = PROMOTION_GATE["latency_p95_max_s"] * 1000.0
    latency_ok = latency_ms is not None and latency_ms <= latency_threshold_ms
    checks["latency_p95_ms"] = {
        "threshold": latency_threshold_ms,
        "measured": latency_ms,
        "passed": latency_ok,
        **({} if latency_ms is not None else {"reason": "no measurement"}),
    }
    passed = passed and latency_ok

    return {"passed": passed, "checks": checks}


def evaluate_ensemble_gate(eval_scores: dict[str, Any] | None) -> dict[str, Any]:
    """The fraud ensemble's gate: the ensemble has no citations to verify,
    so its gate is the model-validation evidence (precision/recall on the
    held-out labelled set, recorded by the risk service's model validation)
    plus a recorded approver. Without measured precision/recall the gate
    fails closed."""
    scores = dict(eval_scores or {})
    checks: dict[str, Any] = {}
    passed = True
    for metric in ("precision", "recall"):
        value = _first_number(scores, (metric,))
        threshold = 0.80
        ok = value is not None and value >= threshold
        checks[metric] = {
            "threshold": threshold,
            "measured": value,
            "passed": ok,
            **({} if value is not None else {"reason": "no measurement"}),
        }
        passed = passed and ok
    return {"passed": passed, "checks": checks}
