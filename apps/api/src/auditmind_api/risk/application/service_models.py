"""Model registry, validation, drift, calibration and playground (split from services.py)."""

from __future__ import annotations

import math
from datetime import UTC, datetime

from auditmind_api.risk.application.combiner import combine_signals
from auditmind_api.risk.application.features import build_feature_matrix
from auditmind_api.risk.application.model_validation import (
    ModelValidationResult,
    ablate_combiner,
    cross_validate_isolation_forest,
    hdbscan_stability,
)
from auditmind_api.risk.application.service_base import (
    _DRIFT_BUCKETS,
    _PSI_EPSILON,
    RiskServiceBase,
)
from auditmind_api.risk.domain.entities import (
    COMBINER_SIGNAL_KEYS,
    AnomalySeverity,
    AnomalyStatus,
    CalibrationBucket,
    DriftBucket,
    ModelCalibration,
    ModelDrift,
    ModelVersion,
    RiskScore,
    RiskScoreExplanation,
    SignalContribution,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError


class RiskModelsMixin(RiskServiceBase):
    async def validate_model(self, engagement_id: str) -> ModelValidationResult:
        """Cross-validated performance of the Isolation Forest / HDBSCAN signals and an ablation
        of the combiner's fixed weights, over this engagement's real, currently-imported
        transactions. See ``model_validation.py``'s module docstring for the ground-truth-proxy
        caveat every field here inherits.
        """
        transactions = await self._transactions.list_for_engagement(engagement_id)
        anomalies = await self._anomalies.list_for_engagement(engagement_id)
        risk_scores = await self._risk_scores.list_for_engagement(engagement_id)

        flagged_ids = {a.transaction_id for a in anomalies if a.transaction_id is not None}
        labels_by_transaction = {txn.id: txn.id in flagged_ids for txn in transactions}

        features = build_feature_matrix(transactions)
        labels = [labels_by_transaction[f.transaction_id] for f in features]

        contributing_factors_by_transaction = {
            score.subject_id: score.contributing_factors
            for score in risk_scores
            if score.subject_type == "transaction"
        }
        baseline_auc, ablation = ablate_combiner(
            contributing_factors_by_transaction, labels_by_transaction
        )

        return ModelValidationResult(
            transaction_count=len(transactions),
            flagged_count=len(flagged_ids),
            isolation_forest=cross_validate_isolation_forest(features, labels),
            hdbscan_stability=hdbscan_stability(features),
            baseline_combined_auc=baseline_auc,
            combiner_ablation=ablation,
        )

    # --- model registry ---------------------------------------------------

    async def list_model_versions(self) -> list[ModelVersion]:
        if self._model_versions is None:
            return []
        return await self._model_versions.list()

    @staticmethod
    def _validate_weights(weights: dict[str, float]) -> None:
        """A registered version must weight exactly the four combiner signals,
        each 0–1, summing to more than 0. A missing key would silently drop a
        signal at score time; an extra key would fail there instead — both are
        rejected here, at registration, with a readable error."""
        if set(weights) != set(COMBINER_SIGNAL_KEYS):
            raise ValidationError(
                "Weights must contain exactly the signals " f"{', '.join(COMBINER_SIGNAL_KEYS)}."
            )
        for name, value in weights.items():
            if not isinstance(value, int | float) or isinstance(value, bool):
                raise ValidationError(f"Weight {name!r} must be a number.")
            if value < 0 or value > 1:
                raise ValidationError(f"Weight {name!r} must be between 0 and 1.")
        if sum(weights.values()) <= 0:
            raise ValidationError("Weights must sum to more than 0.")

    async def create_model_version(
        self,
        *,
        version: str,
        weights: dict[str, float],
        notes: str | None,
        actor_id: str,
        engagement_id: str,
    ) -> ModelVersion:
        if self._model_versions is None:
            raise ValidationError("The model registry is not configured for this service.")
        version = version.strip()
        if not version or len(version) > 32:
            raise ValidationError("Version must be a non-empty string of at most 32 characters.")
        self._validate_weights(weights)
        existing = await self._model_versions.list()
        if any(v.version == version for v in existing):
            raise ValidationError(f"Model version {version!r} already exists.")
        created = await self._model_versions.create(
            version=version, weights=weights, notes=notes, created_by=actor_id
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.model_version_created",
            subject_type="model_version",
            subject_id=created.id,
            before_state=None,
            after_state={"version": version, "weights": weights},
        )
        return created

    async def promote_model_version(
        self, *, version_id: str, actor_id: str, engagement_id: str
    ) -> ModelVersion:
        if self._model_versions is None:
            raise ValidationError("The model registry is not configured for this service.")
        version = await self._model_versions.get(version_id)
        if version is None:
            raise NotFoundError(f"Model version {version_id!r} not found.")
        if version.is_archived:
            raise ValidationError("An archived version cannot be promoted.")
        promoted = await self._model_versions.set_active(version_id)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.model_version_promoted",
            subject_type="model_version",
            subject_id=promoted.id,
            before_state={"version": version.version, "is_active": version.is_active},
            after_state={"version": promoted.version, "is_active": True},
        )
        return promoted

    async def archive_model_version(
        self, *, version_id: str, actor_id: str, engagement_id: str
    ) -> ModelVersion:
        if self._model_versions is None:
            raise ValidationError("The model registry is not configured for this service.")
        version = await self._model_versions.get(version_id)
        if version is None:
            raise NotFoundError(f"Model version {version_id!r} not found.")
        if version.is_active:
            raise ValidationError("The active version cannot be archived. Promote another first.")
        archived = await self._model_versions.set_archived(version_id, archived=True)
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.model_version_archived",
            subject_type="model_version",
            subject_id=archived.id,
            before_state={"version": version.version, "is_archived": False},
            after_state={"version": archived.version, "is_archived": True},
        )
        return archived

    async def model_drift(self, engagement_id: str) -> ModelDrift:
        """Score-distribution drift between the two most recent score versions
        with scores in this engagement, ordered by first computed_at. PSI
        (population stability index) over score quartiles; a zero bucket share
        is smoothed to 0.0001 for the log term (the standard PSI treatment —
        a bucket that emptied or filled entirely is the drift this metric
        exists to catch, and contributing 0 would hide it). Fewer than two
        versions — or an engagement with no scores at all — returns the empty
        shape, not an error: drift is a report, not a precondition."""
        scores = [
            s
            for s in await self._risk_scores.list_for_engagement(engagement_id)
            if s.subject_type == "transaction"
        ]
        by_version: dict[str, list[float]] = {}
        first_seen: dict[str, datetime] = {}
        for score in scores:
            by_version.setdefault(score.score_version, []).append(float(score.score))
            first_seen[score.score_version] = min(
                first_seen.get(score.score_version, score.computed_at), score.computed_at
            )
        if len(by_version) < 2:
            return ModelDrift(
                older_version=None,
                newer_version=None,
                older_count=len(scores),
                newer_count=0,
                older_mean=None,
                newer_mean=None,
                psi=None,
                buckets=[],
            )
        ordered = sorted(by_version, key=lambda v: first_seen[v])
        older_version, newer_version = ordered[-2], ordered[-1]
        older, newer = by_version[older_version], by_version[newer_version]

        def bucket_shares(values: list[float]) -> list[float]:
            total = len(values) or 1
            return [
                sum(1 for v in values if low <= v < high or (high == 100.0 and v == 100.0)) / total
                for _, low, high in _DRIFT_BUCKETS
            ]

        expected = bucket_shares(older)
        actual = bucket_shares(newer)
        buckets: list[DriftBucket] = []
        psi = 0.0
        for (label, _, _), exp, act in zip(_DRIFT_BUCKETS, expected, actual, strict=True):
            # PSI is undefined at a zero share, and a bucket that emptied or
            # filled entirely is exactly the drift this metric exists to
            # catch — so a zero share is smoothed to a small epsilon (the
            # standard PSI treatment) instead of contributing 0 and hiding
            # the shift. The reported shares stay the true shares.
            exp_smoothed = exp if exp > 0 else _PSI_EPSILON
            act_smoothed = act if act > 0 else _PSI_EPSILON
            contribution = (act_smoothed - exp_smoothed) * math.log(act_smoothed / exp_smoothed)
            psi += contribution
            buckets.append(
                DriftBucket(
                    bucket=label,
                    expected_share=round(exp, 4),
                    actual_share=round(act, 4),
                    psi_contribution=round(contribution, 4),
                )
            )
        return ModelDrift(
            older_version=older_version,
            newer_version=newer_version,
            older_count=len(older),
            newer_count=len(newer),
            older_mean=round(sum(older) / len(older), 2) if older else None,
            newer_mean=round(sum(newer) / len(newer), 2) if newer else None,
            psi=round(psi, 4),
            buckets=buckets,
        )

    async def model_calibration(self, engagement_id: str) -> ModelCalibration:
        """Calibration of the current scores: score deciles against the
        human-confirmed true-positive rate among flagged transactions in each
        decile. The ground truth is the same proxy ``validate_model`` uses —
        an anomaly dispositioned ``true_positive``. A decile with no flagged
        transactions reports ``confirmed_rate=None`` (no evidence), never 0."""
        scores = [
            s
            for s in await self._risk_scores.list_for_engagement(engagement_id)
            if s.subject_type == "transaction"
        ]
        if not scores:
            return ModelCalibration(score_version=None, buckets=[])
        anomalies = await self._anomalies.list_for_engagement(engagement_id)
        flagged_by_transaction: dict[str, bool] = {}
        confirmed_by_transaction: dict[str, bool] = {}
        for anomaly in anomalies:
            if anomaly.transaction_id is None:
                continue
            flagged_by_transaction[anomaly.transaction_id] = True
            if anomaly.status == AnomalyStatus.TRUE_POSITIVE:
                confirmed_by_transaction[anomaly.transaction_id] = True
        # The version the most recently computed scores were stamped with.
        latest = max(scores, key=lambda s: s.computed_at)
        buckets: list[CalibrationBucket] = []
        for decile in range(10):
            low, high = decile * 10.0, (decile + 1) * 10.0
            in_bucket = [
                s
                for s in scores
                if low <= float(s.score) < high or (high == 100.0 and float(s.score) == 100.0)
            ]
            flagged = [s for s in in_bucket if flagged_by_transaction.get(s.subject_id)]
            confirmed = [s for s in flagged if confirmed_by_transaction.get(s.subject_id)]
            buckets.append(
                CalibrationBucket(
                    bucket=f"{decile * 10}–{(decile + 1) * 10}",
                    transaction_count=len(in_bucket),
                    flagged_count=len(flagged),
                    confirmed_rate=(round(len(confirmed) / len(flagged), 4) if flagged else None),
                )
            )
        return ModelCalibration(score_version=latest.score_version, buckets=buckets)

    # --- explainable scores + playground ----------------------------------

    @staticmethod
    def _explanation_from_factors(score: RiskScore) -> RiskScoreExplanation:
        """Builds the checkable explanation from a stored score's
        ``contributing_factors`` (``{signal: {value, weight}}`` plus
        ``final_score``), as written by ``combine_signals``. The contributions
        are renormalised over exactly the signals present, so they sum to the
        final score — the same arithmetic the combiner used."""
        present: list[tuple[str, float, float]] = []
        for signal in COMBINER_SIGNAL_KEYS:
            raw = score.contributing_factors.get(signal)
            if not isinstance(raw, dict):
                continue
            value = raw.get("value")
            weight = raw.get("weight")
            if isinstance(value, int | float) and isinstance(weight, int | float):
                present.append((signal, float(value), float(weight)))
        total_weight = sum(w for _, _, w in present)
        contributions = [
            SignalContribution(
                signal=signal,
                value=round(value, 2),
                weight=weight,
                weighted_contribution=(
                    round(value * weight / total_weight, 2) if total_weight > 0 else 0.0
                ),
            )
            for signal, value, weight in present
        ]
        final_raw = score.contributing_factors.get("final_score")
        final = float(final_raw) if isinstance(final_raw, int | float) else float(score.score)
        return RiskScoreExplanation(
            score_id=score.id,
            engagement_id=score.engagement_id,
            subject_type=score.subject_type,
            subject_id=score.subject_id,
            score=score.score,
            score_version=score.score_version,
            contributions=contributions,
            final_score=round(final, 2),
            computed_at=score.computed_at,
        )

    async def get_risk_score_explanation(
        self, score_id: str, *, engagement_id: str
    ) -> RiskScoreExplanation:
        score = await self._risk_scores.get(score_id)
        if score is None or score.engagement_id != engagement_id:
            raise NotFoundError(f"Risk score {score_id!r} not found.")
        return self._explanation_from_factors(score)

    async def playground_score(
        self,
        *,
        rule_severity: AnomalySeverity | None,
        isolation_forest_score: float | None,
        hdbscan_is_noise: bool | None,
        vendor_transaction_count: int | None,
        weights: dict[str, float] | None = None,
    ) -> RiskScoreExplanation:
        """What-if scoring through the real combiner: the caller supplies the
        four ensemble signals (any may be omitted) and optionally overrides
        the weights; the returned explanation shows exactly how the score was
        built. This exercises the production combiner, not a toy copy — but it
        scores *supplied signals*, it does not run Isolation Forest or HDBSCAN
        on a transaction (that needs the engagement's fitted models and data).
        """
        if weights is not None:
            self._validate_weights(weights)
        combined = combine_signals(
            rule_engine_max_severity=rule_severity,
            isolation_forest_score=isolation_forest_score,
            hdbscan_is_noise=hdbscan_is_noise,
            vendor_transaction_count=vendor_transaction_count,
            weights=weights,
        )
        now = datetime.now(UTC)
        synthetic = RiskScore(
            id="playground",
            engagement_id="playground",
            subject_type="transaction",
            subject_id="playground",
            score=combined.score,
            score_version="playground",
            contributing_factors=combined.contributing_factors,
            computed_at=now,
        )
        return self._explanation_from_factors(synthetic)

    # --- experiments (MLflow-style runs) -----------------------------------
