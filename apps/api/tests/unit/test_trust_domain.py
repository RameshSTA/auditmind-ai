"""Domain tests for the Trust Pack — the pure functions the whole pack
stands on: the quarter period, the rule false-positive rate, the per-model
report row, the generated model card, and the disclosure wording itself
(effective dates, the ISA 500 non-claim, the small-business note, the Type
II honesty line). No database, no service, no router here."""

from __future__ import annotations

from datetime import UTC, datetime

from auditmind_api.trust.application.services import (
    build_model_card,
    build_model_row,
    quarter_period,
    rule_false_positive_rate,
)
from auditmind_api.trust.domain import disclosures
from auditmind_api.trust.domain.entities import RegistryVersionRow, StandingRunRow


def _run(**overrides: object) -> StandingRunRow:
    base: dict[str, object] = {
        "id": "run-1",
        "engagement_id": "eng-1",
        "model_alias": "audit-primary",
        "eval_mode": "champion",
        "case_count": 8,
        "pass_count": 7,
        "aggregate": {
            "eval_kind": "standing",
            "citation_precision": 0.9,
            "citation_recall": 0.85,
            "abstention_rate": 1.0,
            "canary_cases": 2,
            "cost_per_task_usd": 0.02,
            "latency_p50_ms": 1200.0,
            "latency_p95_ms": 2400.0,
            "rule_metrics": {
                "labels_available": True,
                "rules": [
                    {
                        "rule": "duplicate",
                        "true_positives": 4,
                        "false_positives": 1,
                        "false_negatives": 0,
                        "measurable": True,
                    },
                    {
                        "rule": "split",
                        "true_positives": 0,
                        "false_positives": 0,
                        "false_negatives": 0,
                        "measurable": False,
                    },
                ],
            },
        },
        "created_at": datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
    }
    base.update(overrides)
    return StandingRunRow(**base)  # type: ignore[arg-type]


def _version(**overrides: object) -> RegistryVersionRow:
    base: dict[str, object] = {
        "id": "ver-1",
        "alias": "audit-primary",
        "vendor_model_id": "anthropic/claude-sonnet-5-5",
        "provider": "anthropic",
        "status": "prod",
        "alias_role": "champion",
        "residency": "global",
        "eval_scores": {
            "citation_precision": 0.9,
            "citation_recall": 0.85,
            "abstention_rate": 1.0,
            "cost_per_task_usd": 0.02,
            "latency_p95_ms": 2400.0,
        },
        "eval_run_id": "run-1",
        "approver": "user-1",
        "deployed_at": datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
        "index_pricing": {"input_per_million": 2.0, "output_per_million": 10.0},
        "pricing_source": "Secondary aggregators, Nov–Dec 2026.",
    }
    base.update(overrides)
    return RegistryVersionRow(**base)  # type: ignore[arg-type]


def test_quarter_period_boundaries() -> None:
    assert quarter_period(datetime(2026, 1, 1, tzinfo=UTC)) == "2026-Q1"
    assert quarter_period(datetime(2026, 12, 3, tzinfo=UTC)) == "2026-Q4"
    assert quarter_period(datetime(2027, 4, 1, tzinfo=UTC)) == "2027-Q2"


def test_rule_false_positive_rate_counts_flagged_only() -> None:
    # 1 false positive over 5 flagged (4 TP + 1 FP); the unmeasurable rule
    # contributes nothing.
    run = _run()
    aggregate = run.aggregate
    assert isinstance(aggregate, dict)
    assert rule_false_positive_rate(aggregate.get("rule_metrics")) == 0.2


def test_rule_false_positive_rate_is_none_without_labels() -> None:
    assert rule_false_positive_rate({"labels_available": False, "rules": []}) is None
    assert rule_false_positive_rate(None) is None
    assert rule_false_positive_rate({"labels_available": True, "rules": []}) is None


def test_build_model_row_copies_measured_numbers_and_cites_the_run() -> None:
    row = build_model_row(_run())
    assert row.model_alias == "audit-primary"
    assert row.run_id == "run-1"
    assert row.citation_precision == 0.9
    assert row.citation_recall == 0.85
    assert row.abstention_rate == 1.0
    assert row.false_positive_rate == 0.2
    assert row.cost_per_task_usd == 0.02
    assert row.latency_p50_ms == 1200.0
    assert row.latency_p95_ms == 2400.0
    assert row.case_count == 8
    assert row.pass_count == 7


def test_build_model_row_reports_unmeasured_metrics_as_none() -> None:
    run = _run(aggregate={"eval_kind": "standing"})
    row = build_model_row(run)
    assert row.citation_precision is None
    assert row.cost_per_task_usd is None
    assert row.latency_p50_ms is None
    assert row.false_positive_rate is None


def test_build_model_card_prefers_recorded_eval_scores() -> None:
    card = build_model_card(_version(), latest_run=None)
    assert card.alias == "audit-primary"
    assert card.vendor_model_id == "anthropic/claude-sonnet-5-5"
    assert card.eval_scores is not None
    assert card.eval_scores["citation_precision"] == 0.9
    assert card.eval_run_id == "run-1"
    assert card.pricing_basis == "INDEX"
    assert card.index_pricing is not None
    assert "Primary agentic and RAG" in card.intended_use
    assert "no audit-specific public benchmark" in card.known_limits.lower()
    assert "not used for training" in card.data_handling
    assert "US/global" in card.residency_note


def test_build_model_card_falls_back_to_latest_run_then_to_none() -> None:
    unmeasured = _version(eval_scores=None, eval_run_id=None)
    card = build_model_card(unmeasured, latest_run=_run())
    assert card.eval_scores is not None
    assert card.eval_scores["citation_precision"] == 0.9
    assert card.eval_run_id == "run-1"

    card_none = build_model_card(unmeasured, latest_run=None)
    assert card_none.eval_scores is None
    assert card_none.eval_run_id is None


def test_build_model_card_labels_legacy_alias_as_deprecated() -> None:
    card = build_model_card(
        _version(alias="gpt-4o-legacy", vendor_model_id="gpt-4o", provider="openai"),
        latest_run=None,
    )
    assert "Deprecated" in card.intended_use
    assert "Legacy" in card.known_limits


def test_automated_decisions_disclosure_dates_and_notes() -> None:
    disclosure = disclosures.AUTOMATED_DECISIONS_DISCLOSURE
    assert disclosure["effective_from"] == "2026-12-10"
    assert "Privacy Principles 1.7" in str(disclosure["law"])
    decision_types = disclosure["decision_types"]
    assert isinstance(decision_types, list) and len(decision_types) == 4
    assert "NOT removed" in str(disclosure["small_business_note"])
    assert "never part of an automated" in str(disclosure["personal_information_used"])


def test_reliance_note_dates_and_isa_500_non_claim() -> None:
    note = disclosures.RELIANCE_NOTE
    assert note["effective_from"] == "2026-12-15"
    assert "Periods beginning on or after 15 December 2026" in str(note["effective_scope"])
    assert "Full-population" in str(note["can_rely_on"])
    assert "completeness" in str(note["can_rely_on"])
    assert "not a certifier" in str(note["cannot_rely_on"])
    assert "does not exist yet" in str(note["isa_500_note"])


def test_eval_known_limits_state_no_audit_benchmark() -> None:
    assert "No audit-specific public benchmark exists" in disclosures.EVAL_KNOWN_LIMITS
    assert "publish nothing" in disclosures.EVAL_KNOWN_LIMITS
    assert "accuracy %" in disclosures.EVAL_KNOWN_LIMITS
