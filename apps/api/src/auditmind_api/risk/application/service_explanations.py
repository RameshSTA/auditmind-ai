"""Anomaly and ML explanations, verbalisation and feedback (split from services.py)."""

from __future__ import annotations

from datetime import UTC, datetime

from auditmind_api.risk.application.anomaly_explanations import (
    build_anomaly_explanation,
)
from auditmind_api.risk.application.features import build_feature_matrix, normalized_vendor_name
from auditmind_api.risk.application.feedback import (
    suggest_thresholds,
    summarize_feedback,
)
from auditmind_api.risk.application.llm_verbalisation import (
    VERBALISATION_MODEL_ALIAS,
    VERBALISATION_PROMPT_VERSION,
    VerbalisationOutcome,
)
from auditmind_api.risk.application.ml_explanations import (
    build_vendor_contexts,
    explain_ml_flag,
)
from auditmind_api.risk.application.ml_signals import (
    compute_hdbscan_noise_flags,
    compute_isolation_forest_scores,
)
from auditmind_api.risk.application.service_base import (
    _SEVERITY_RANK,
    RiskServiceBase,
)
from auditmind_api.risk.application.standing_eval import (
    load_employee_roster,
)
from auditmind_api.risk.domain.entities import (
    AnomalyExplanation,
    AnomalySeverity,
    MlExplanation,
    MlFeatureReason,
    RiskScore,
    VerbalisationSettings,
)
from auditmind_api.shared.errors import NotFoundError


class RiskExplanationsMixin(RiskServiceBase):
    async def ml_explanation(self, score_id: str, *, engagement_id: str) -> MlExplanation:
        """The top-3 plain-English features behind one stored risk score. The
        Isolation Forest / HDBSCAN signals are recomputed over the engagement's
        current transactions (both are deterministic — fixed random state —
        so the recomputation matches the score run), and the vendor context
        comes from the same population. The score itself is read, never
        recomputed: the explanation explains the stored score."""
        score = await self._risk_scores.get(score_id)
        if score is None or score.engagement_id != engagement_id:
            raise NotFoundError(f"Risk score {score_id!r} not found.")
        transactions = await self._transactions.list_for_engagement(engagement_id)
        transaction = next((t for t in transactions if t.id == score.subject_id), None)
        if transaction is None:
            raise NotFoundError(
                f"Transaction {score.subject_id!r} for risk score {score_id!r} not found."
            )
        features = build_feature_matrix(transactions)
        feature_by_id = {f.transaction_id: f for f in features}
        isolation_scores = compute_isolation_forest_scores(features)
        noise_flags = compute_hdbscan_noise_flags(features)
        anomalies = await self._anomalies.list_for_engagement(engagement_id)
        max_severity: AnomalySeverity | None = None
        for anomaly in anomalies:
            if anomaly.transaction_id != transaction.id:
                continue
            if (
                max_severity is None
                or _SEVERITY_RANK[anomaly.severity] > _SEVERITY_RANK[max_severity]
            ):
                max_severity = anomaly.severity
        contexts = build_vendor_contexts(transactions, load_employee_roster())
        vendor = normalized_vendor_name(transaction)
        reasons = explain_ml_flag(
            transaction=transaction,
            features=feature_by_id.get(transaction.id),
            isolation_forest_score=isolation_scores.get(transaction.id),
            hdbscan_is_noise=noise_flags.get(transaction.id),
            rule_severity=max_severity,
            vendor_context=contexts.get(vendor) if vendor is not None else None,
        )
        return MlExplanation(
            score_id=score.id,
            engagement_id=score.engagement_id,
            subject_type=score.subject_type,
            subject_id=score.subject_id,
            score=score.score,
            score_version=score.score_version,
            reasons=reasons,
            computed_at=score.computed_at,
        )

    async def anomaly_explanation(
        self, anomaly_id: str, *, engagement_id: str
    ) -> AnomalyExplanation:
        """The full Wave 8 explanation for one anomaly: the plain-language
        summary, the engine-produced drivers with their numbers, the exact
        ledger lines, what would disprove it, and a confidence with a
        "why not higher/lower" note — plus the ACFE-benchmark cost of
        waiting. The score itself is read, never recomputed; the ML
        features / Isolation Forest / HDBSCAN signals are recomputed over
        the engagement's current transactions (both deterministic, so the
        recomputation matches the score run), exactly as ``ml_explanation``
        does. A population-level anomaly (Benford) has no transaction, so
        its explanation carries population drivers only and no per-alert
        cost-of-waiting figure."""
        anomaly = await self._anomalies.get(anomaly_id)
        if anomaly is None or anomaly.engagement_id != engagement_id:
            raise NotFoundError(f"Anomaly {anomaly_id!r} not found.")
        transactions = await self._transactions.list_for_engagement(engagement_id)
        transaction = next(
            (t for t in transactions if t.id == anomaly.transaction_id),
            None,
        )
        if anomaly.transaction_id is not None and transaction is None:
            raise NotFoundError(
                f"Transaction {anomaly.transaction_id!r} for anomaly " f"{anomaly_id!r} not found."
            )
        risk_score: RiskScore | None = None
        if transaction is not None:
            scores = await self._risk_scores.list_for_engagement(engagement_id)
            risk_score = next(
                (
                    s
                    for s in scores
                    if s.subject_type == "transaction" and s.subject_id == transaction.id
                ),
                None,
            )
        if transaction is None:
            ml_reasons: tuple[MlFeatureReason, ...] = ()
            vendor_context = None
        else:
            features = build_feature_matrix(transactions)
            feature_by_id = {f.transaction_id: f for f in features}
            isolation_scores = compute_isolation_forest_scores(features)
            noise_flags = compute_hdbscan_noise_flags(features)
            anomalies = await self._anomalies.list_for_engagement(engagement_id)
            max_severity: AnomalySeverity | None = None
            for other in anomalies:
                if other.transaction_id != transaction.id:
                    continue
                if (
                    max_severity is None
                    or _SEVERITY_RANK[other.severity] > _SEVERITY_RANK[max_severity]
                ):
                    max_severity = other.severity
            contexts = build_vendor_contexts(transactions, load_employee_roster())
            vendor = normalized_vendor_name(transaction)
            vendor_context = contexts.get(vendor) if vendor is not None else None
            ml_reasons = explain_ml_flag(
                transaction=transaction,
                features=feature_by_id.get(transaction.id),
                isolation_forest_score=isolation_scores.get(transaction.id),
                hdbscan_is_noise=noise_flags.get(transaction.id),
                rule_severity=max_severity,
                vendor_context=vendor_context,
            )
        return build_anomaly_explanation(
            anomaly=anomaly,
            transaction=transaction,
            transactions=transactions,
            vendor_context=vendor_context,
            ml_reasons=ml_reasons,
            risk_score=risk_score,
            generated_at=datetime.now(UTC),
        )

    async def get_verbalisation_settings(self, engagement_id: str) -> VerbalisationSettings:
        """The engagement's LLM verbalisation toggle. No row (or no store
        wired) means disabled — the LLM leg is never on by accident."""
        if self._verbalisation_settings is None:
            return VerbalisationSettings(engagement_id=engagement_id)
        stored = await self._verbalisation_settings.get(engagement_id)
        return stored or VerbalisationSettings(engagement_id=engagement_id)

    async def set_verbalisation_settings(
        self, engagement_id: str, *, enabled: bool, enabled_by: str
    ) -> VerbalisationSettings:
        """Enables or disables the LLM verbalisation leg for the engagement.
        Every change sets ``eval_pending`` — the standing eval must re-run
        under the new setting before the published numbers can be trusted
        again — and is recorded in the audit trail."""
        if self._verbalisation_settings is None:
            raise NotFoundError("Verbalisation settings are not configured for this deployment.")
        settings = await self._verbalisation_settings.upsert(
            engagement_id=engagement_id,
            llm_verbalisation_enabled=enabled,
            enabled_by=enabled_by,
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=enabled_by,
            action="risk.verbalisation_settings_changed",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={
                "llm_verbalisation_enabled": enabled,
                "eval_pending": True,
            },
        )
        return settings

    async def llm_verbalisation(
        self,
        explanation: AnomalyExplanation,
        *,
        engagement_id: str,
        actor_id: str,
    ) -> dict[str, object]:
        """The LLM leg for one deterministic explanation, behind the
        per-engagement toggle. Disabled (or no verbaliser wired) means no
        model is called and the deterministic verbalisation is the answer.
        An abstention — no gateway, gateway error, invalid citations,
        invented numbers, or the model abstaining — is returned as data
        with the reason, and the deterministic verbalisation stays the
        fallback. A used verbalisation and every abstention under an
        enabled toggle are recorded in the audit trail with the model,
        cost, and prompt version (the provenance the response carries)."""
        settings = await self.get_verbalisation_settings(engagement_id)
        base: dict[str, object] = {
            "enabled": settings.llm_verbalisation_enabled,
            "eval_pending": settings.eval_pending,
            "model_alias": VERBALISATION_MODEL_ALIAS,
            "prompt_version": VERBALISATION_PROMPT_VERSION,
        }
        if not settings.llm_verbalisation_enabled:
            return {
                **base,
                "used": False,
                "text": None,
                "cost_usd": None,
                "abstained": False,
                "abstention_reason": "llm_verbalisation_disabled",
                "fallback_used": True,
                "offending_driver_ids": [],
                "offending_numbers": [],
            }
        if self._anomaly_verbaliser is None:
            outcome = VerbalisationOutcome(
                text=None,
                model_alias=VERBALISATION_MODEL_ALIAS,
                model_used=False,
                prompt_version=VERBALISATION_PROMPT_VERSION,
                abstained=True,
                abstention_reason=(
                    "not_configured: no verbalisation gateway is wired. "
                    "No model was called; this is not a verbalisation."
                ),
            )
        else:
            outcome = await self._anomaly_verbaliser.verbalise(
                engagement_id=engagement_id, explanation=explanation
            )
        if outcome.model_used:
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=actor_id,
                action="risk.anomaly_verbalisation_used",
                subject_type="anomaly",
                subject_id=explanation.anomaly_id,
                before_state=None,
                after_state={
                    "model_alias": outcome.model_alias,
                    "prompt_version": outcome.prompt_version,
                    "cost_usd": outcome.cost_usd,
                },
            )
        else:
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=actor_id,
                action="risk.anomaly_verbalisation_abstained",
                subject_type="anomaly",
                subject_id=explanation.anomaly_id,
                before_state=None,
                after_state={
                    "abstention_reason": outcome.abstention_reason,
                    "model_alias": outcome.model_alias,
                    "prompt_version": outcome.prompt_version,
                },
            )
        return {
            **base,
            "used": outcome.model_used,
            "text": outcome.text,
            "model_alias": outcome.model_alias,
            "prompt_version": outcome.prompt_version,
            "cost_usd": outcome.cost_usd,
            "abstained": outcome.abstained,
            "abstention_reason": outcome.abstention_reason,
            "fallback_used": not outcome.model_used,
            "offending_driver_ids": list(outcome.offending_driver_ids),
            "offending_numbers": list(outcome.offending_numbers),
        }

    async def feedback_summary(self, engagement_id: str) -> dict[str, object]:
        """The feedback loop's read side: per-rule disposition counts and false-
        positive rates, plus the threshold suggestions those dispositions
        support. Suggestions are proposals only — see ``feedback.py``."""
        anomalies = await self._anomalies.list_for_engagement(engagement_id)
        feedback = summarize_feedback(anomalies)
        overrides = await self._rule_config_overrides()
        suggestions = suggest_thresholds(feedback, current_configs=overrides)
        return {
            "engagement_id": engagement_id,
            "feedback": [
                {
                    "rule": entry.rule,
                    "total": entry.total,
                    "confirmed": entry.confirmed,
                    "dismissed": entry.dismissed,
                    "still_open": entry.still_open,
                    "decided": entry.decided,
                    "false_positive_rate": entry.false_positive_rate,
                }
                for entry in feedback
            ],
            "suggestions": [
                {
                    "rule": entry.rule,
                    "parameter": entry.parameter,
                    "current_value": entry.current_value,
                    "suggested_value": entry.suggested_value,
                    "rationale": entry.rationale,
                    "basis": entry.basis,
                    "status": entry.status,
                    "requires_human_approval": entry.requires_human_approval,
                }
                for entry in suggestions
            ],
        }
