"""Application service orchestrating transaction import and the rule-engine scan.

No SQL, no HTTP, no framework import here — only coordination of the ports and the pure rule
functions in ``rules.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from auditmind_api.risk.application.combiner import combine_signals
from auditmind_api.risk.application.data_quality import (
    DataQualityReport,
    check_transaction_records,
)
from auditmind_api.risk.application.exceptions import (
    InvalidAnomalyTransitionError,
    InvalidTransactionRecordsError,
)
from auditmind_api.risk.application.features import build_feature_matrix, normalized_vendor_name
from auditmind_api.risk.application.file_import import (
    RejectedFileRow,
    TransactionFileImportResult,
    dedupe_key_for_record,
    parse_transaction_file,
)
from auditmind_api.risk.application.ml_signals import (
    compute_hdbscan_noise_flags,
    compute_isolation_forest_scores,
)
from auditmind_api.risk.application.rule_catalog import rule_catalog_dicts
from auditmind_api.risk.application.rules import (
    AnomalyCandidate,
    EmployeeRecord,
    detect_benford_deviation,
    detect_duplicate_payments,
    detect_split_payments,
    detect_threshold_and_round_dollar,
    detect_vendor_employee_matches,
)
from auditmind_api.risk.application.service_base import (
    _CURRENT_SCORE_VERSION,
    _SEVERITY_RANK,
    RiskServiceBase,
    logger,
)
from auditmind_api.risk.application.service_experiments import RiskExperimentsMixin
from auditmind_api.risk.application.service_explanations import RiskExplanationsMixin
from auditmind_api.risk.application.service_models import RiskModelsMixin
from auditmind_api.risk.application.standing_eval import (
    StandingEvalResult,
    evaluate_rules,
    load_employee_roster,
    load_eval_labels,
)
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalySeverity,
    AnomalyStatus,
    AnomalyType,
    DataQualityReportRecord,
    RiskScore,
    RuleConfig,
    Transaction,
)
from auditmind_api.risk.domain.ports import (
    RuleConfigRepository,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError


class RiskService(RiskExplanationsMixin, RiskModelsMixin, RiskExperimentsMixin, RiskServiceBase):
    @staticmethod
    def _threshold_params(
        overrides: dict[str, dict[str, Any]],
        *,
        structuring_threshold: Decimal | None = None,
    ) -> tuple[Decimal, float, int, int]:
        """Merges approved overrides over the engine defaults into the four
        tunable values the scan and standing eval both need: structuring
        threshold, structuring floor fraction, duplicate window (days), split
        window (days). A malformed stored value falls back to its default —
        the store is written only through the approval path, so this is
        defence, not a normal path. An explicitly passed
        ``structuring_threshold`` (the scan request's) is used only when no
        approved threshold override exists: an approved threshold is a
        governance decision a per-request parameter must not silently bypass."""
        from auditmind_api.risk.domain.entities import RULE_CONFIG_DEFAULTS

        def _float(value: Any, default: float) -> float:
            return (
                float(value)
                if isinstance(value, int | float) and not isinstance(value, bool)
                else default
            )

        def _int(value: Any, default: int) -> int:
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else default

        structuring = overrides.get("threshold_structuring", {})
        duplicate = overrides.get("duplicate_payment", {})
        split = overrides.get("split_payment", {})
        threshold_raw = structuring.get("structuring_threshold")
        threshold = structuring_threshold
        if threshold is None:
            threshold = Decimal("10000")
        if isinstance(threshold_raw, str):
            try:
                threshold = Decimal(threshold_raw)
            except Exception:
                threshold = Decimal("10000")
        return (
            threshold,
            _float(
                structuring.get("structuring_floor_pct"),
                float(RULE_CONFIG_DEFAULTS["threshold_structuring"]["structuring_floor_pct"]),
            ),
            _int(
                duplicate.get("date_proximity_days"),
                int(RULE_CONFIG_DEFAULTS["duplicate_payment"]["date_proximity_days"]),
            ),
            _int(
                split.get("window_days"),
                int(RULE_CONFIG_DEFAULTS["split_payment"]["window_days"]),
            ),
        )

    async def _persist_data_quality_report(
        self,
        *,
        engagement_id: str,
        batch_id: str,
        report: DataQualityReport,
        created_by: str,
    ) -> None:
        """Best-effort: persisting the audit report must never change the import's own
        outcome — a recorder failure must not turn a valid import into an error, nor mask
        the 422 an invalid batch already earned. If the recorder is absent or its write
        raises, the report is simply not persisted."""
        if self._dq_reports is None:
            return
        try:
            await self._dq_reports.record(
                DataQualityReportRecord(
                    id=str(uuid.uuid4()),
                    engagement_id=engagement_id,
                    batch_id=batch_id,
                    total_records=report.total_records,
                    error_count=len(report.errors),
                    warning_count=len(report.warnings),
                    is_valid=report.is_valid,
                    issues=tuple(
                        {
                            "record_index": issue.record_index,
                            "field": issue.field,
                            "code": issue.code,
                            "severity": issue.severity,
                            "message": issue.message,
                        }
                        for issue in report.issues
                    ),
                    created_by=created_by,
                    created_at=datetime.now(UTC),
                )
            )
        except Exception:
            return

    async def import_transactions(
        self,
        *,
        engagement_id: str,
        records: list[dict[str, Any]],
        created_by: str,
    ) -> list[Transaction]:
        """Bulk-imports transaction records for an engagement.

        Each record must already carry properly-typed ``amount`` (``Decimal``), ``currency``,
        ``source_system``, ``transaction_date`` (``date``), and a JSON-safe ``raw_payload`` —
        parsing and JSON-safety are the interface layer's job; this layer only coordinates. There
        is no ERP connector, so this is the only path transaction data enters the platform.

        Before anything is persisted, the whole batch runs through the data-quality checks in
        ``data_quality.py``: a record that cannot be safely persisted (missing/wrong-typed
        field, non-finite amount, malformed currency, non-mapping payload) raises
        ``InvalidTransactionRecordsError`` (HTTP 422) and *nothing* is written, so a bad batch
        can never half-import. Suspicious-but-persistable records (a duplicate of an earlier
        row in the same batch, a non-positive amount, a future date) are imported anyway —
        a duplicate payment is exactly what the duplicate-payment rule exists to detect,
        so blocking it here would hide the signal.

        The check's report is persisted (when a recorder is wired) *before* either outcome
        above — before the 422 on an invalid batch and before ``bulk_create`` on a valid
        one — so a failed import is still auditable through
        ``GET .../data-quality-reports``. The import response itself is unchanged (still
        just the list of transactions); the report is retrieved by its id / batch id via
        ``get_data_quality_report`` / ``list_data_quality_reports``.
        """
        report = check_transaction_records(records)
        await self._persist_data_quality_report(
            engagement_id=engagement_id,
            batch_id=str(uuid.uuid4()),
            report=report,
            created_by=created_by,
        )
        if not report.is_valid:
            raise InvalidTransactionRecordsError(report)

        now = datetime.now(UTC)
        transactions = [
            Transaction(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                source_system=record["source_system"],
                amount=record["amount"],
                currency=record["currency"],
                transaction_date=record["transaction_date"],
                raw_payload=record["raw_payload"],
                created_by=created_by,
                created_at=now,
            )
            for record in records
        ]
        return await self._transactions.bulk_create(transactions)

    async def import_transaction_file(
        self,
        *,
        engagement_id: str,
        filename: str,
        content: bytes,
        created_by: str,
    ) -> TransactionFileImportResult:
        """Imports AP transactions from a CSV/XLSX file (Phase 1, item 9).

        Parse → data-quality check → dedupe against existing rows → import
        through ``import_transactions`` (same DQ report, same persistence).
        Unlike the JSON path, a bad row does not fail the batch: rows the
        parser or the DQ check reject are reported with reasons and the valid
        rows import. A row duplicating an existing transaction (same vendor,
        invoice number, amount, date) is rejected as a duplicate, so
        re-importing the same export is a no-op for rows already present.
        The import is audit-logged with its counts either way.
        """
        parsed = parse_transaction_file(content, filename)
        if parsed.total_rows == 0:
            raise ValidationError("Transaction file has no data rows.")

        rejected: list[RejectedFileRow] = list(parsed.rejected_rows)
        # Data-quality check on the parsed records: error rows join the
        # rejected list (with the DQ message as the reason) instead of
        # failing the whole import.
        report = check_transaction_records(list(parsed.records))
        invalid_indices = set(report.invalid_record_indices)
        indexed_valid: list[tuple[int, dict[str, Any]]] = [
            (index, record)
            for index, record in enumerate(parsed.records)
            if index not in invalid_indices
        ]
        for index in sorted(invalid_indices):
            messages = "; ".join(issue.message for issue in report.issues_for_record(index))
            rejected.append(RejectedFileRow(row_number=index + 2, reason=messages))

        # Dedupe against rows already in this engagement.
        existing = await self._transactions.list_for_engagement(engagement_id)
        existing_keys = {
            (
                str(t.raw_payload.get("vendor_name", "")).strip().casefold(),
                str(t.raw_payload.get("invoice_number", "")).strip(),
                t.amount,
                t.transaction_date,
            )
            for t in existing
        }
        deduped_records: list[dict[str, Any]] = []
        for original_index, record in indexed_valid:
            if dedupe_key_for_record(record) in existing_keys:
                rejected.append(
                    RejectedFileRow(
                        row_number=original_index + 2,
                        reason=(
                            "Duplicate of a transaction already in this engagement "
                            "(same vendor, invoice number, amount, date)."
                        ),
                    )
                )
            else:
                deduped_records.append(record)

        imported: list[Transaction] = []
        if deduped_records:
            imported = await self.import_transactions(
                engagement_id=engagement_id,
                records=deduped_records,
                created_by=created_by,
            )

        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=created_by,
            action="risk.transaction_file_imported",
            subject_type="engagement",
            subject_id=engagement_id,
            before_state=None,
            after_state={
                "filename": filename,
                "source_system": parsed.source_system,
                "total_rows": parsed.total_rows,
                "imported_count": len(imported),
                "rejected_count": len(rejected),
            },
        )
        return TransactionFileImportResult(
            filename=filename,
            total_rows=parsed.total_rows,
            imported_count=len(imported),
            rejected_rows=tuple(sorted(rejected, key=lambda r: r.row_number)),
        )

    async def standing_eval(self, engagement_id: str) -> StandingEvalResult:
        """The standing rule-engine evaluation over this engagement's real
        transactions, scored against the labelled sample set (see
        ``application/standing_eval.py``). Computed live — the rule engine and
        the labels are both deterministic, so the numbers are always current
        and never a stale stored copy. An engagement without the labelled
        transactions still gets a result (``labels_available`` is false and
        the Benford observation stands on its own). The vendor-employee rule
        scores against the sample-data roster when no engagement roster has
        been supplied — a real engagement's roster is passed to the scan, not
        stored here.

        Honesty note: there is no per-engagement labels or roster store in
        this codebase — the only labels are ``sample-data/eval-labels.json``
        and the only roster ``sample-data/employee-roster.json`` — so the
        precision/recall numbers are always measured against that demo
        population, never against this engagement's own ground truth. The
        result carries ``labels_available`` / ``roster_available`` next to
        the numbers so no surface can present them as engagement-measured,
        and a zero denominator reports ``None``, never a 1.0 from no data."""
        transactions = await self._transactions.list_for_engagement(engagement_id)
        overrides = await self._rule_config_overrides()
        threshold, floor_pct, duplicate_window, split_window = self._threshold_params(overrides)
        return evaluate_rules(
            transactions,
            load_eval_labels(),
            engagement_id=engagement_id,
            structuring_threshold=threshold,
            structuring_floor_pct=floor_pct,
            duplicate_window_days=duplicate_window,
            split_window_days=split_window,
        )

    async def rule_catalog(self, engagement_id: str) -> dict[str, object]:
        """The rule catalog merged with measured performance: each catalog
        entry (definition, threshold, population, expected false-positive
        rate) plus the standing eval's precision/recall where the rule is
        measurable — measured against the labelled *sample* set, not against
        this engagement's own ground truth (no per-engagement labels store
        exists; see ``standing_eval``) — and the Benford observation
        (fired/not, MAD, sample size) with its reliability note. Benford is
        never given a precision/recall — the catalog entry and the eval agree
        on that, and this merge preserves it. ``labels_available`` /
        ``roster_available`` travel with the numbers so the UI can say
        whether they were measured at all."""
        result = await self.standing_eval(engagement_id)
        measured = {rule.rule: rule for rule in result.rules}
        rules: list[dict[str, object]] = []
        for entry in rule_catalog_dicts():
            rule_id = str(entry["rule"])
            live = measured.get(rule_id)
            rules.append(
                {
                    **entry,
                    "measured_precision": live.precision if live else None,
                    "measured_recall": live.recall if live else None,
                    "measured_flagged_external_ids": (
                        list(live.flagged_external_ids) if live else []
                    ),
                    "measured": live is not None,
                }
            )
        return {
            "engagement_id": engagement_id,
            "transaction_count": result.transaction_count,
            "labels_available": result.labels_available,
            "roster_available": result.roster_available,
            "rules": rules,
            "benford": {
                "fired": result.benford_fired,
                "mad": result.benford_mad,
                "sample_size": result.benford_sample_size,
                "notes": result.benford_notes,
                "reliability": (
                    "Population-level only, unreliable under ~1,000 records; "
                    "never scored as precision/recall."
                ),
            },
        }

    # --- ML explanations + the feedback loop (Wave 3, item 2) ---------------

    def _require_rule_configs(self) -> RuleConfigRepository:
        if self._rule_configs is None:
            raise ValidationError("The rule-config store is not configured for this service.")
        return self._rule_configs

    async def list_rule_configs(self) -> list[RuleConfig]:
        """Approved threshold overrides, one per rule that has any. An empty
        list means the engine runs entirely on its defaults."""
        return await self._require_rule_configs().list()

    async def approve_threshold_suggestion(
        self,
        *,
        rule: str,
        parameter: str,
        suggested_value: float | int,
        actor_id: str,
        engagement_id: str,
    ) -> RuleConfig:
        """Approves a live feedback suggestion and writes it into the rule-config
        store — the only write path into the store, and a human act: the
        service recomputes the suggestion from the current dispositions and
        refuses a value that no longer matches (a stale suggestion, or one
        invented by the caller), so an approval always approves what the
        feedback loop actually proposed. The approval is audit-logged, and the
        next scan and standing eval honour the new value. Thresholds never
        auto-adjust: this method is the whole loop's write side."""
        summary = await self.feedback_summary(engagement_id)
        suggestions = summary.get("suggestions")
        live: dict[str, Any] | None = None
        if isinstance(suggestions, list):
            for entry in suggestions:
                if (
                    isinstance(entry, dict)
                    and entry.get("rule") == rule
                    and entry.get("parameter") == parameter
                ):
                    live = entry
                    break
        if live is None or live.get("suggested_value") is None:
            raise ValidationError(
                f"No live threshold suggestion exists for rule {rule!r} "
                f"(parameter {parameter!r}) — re-run the feedback summary; "
                "a suggestion with no proposed value cannot be approved."
            )
        live_value = live["suggested_value"]
        if not isinstance(live_value, int | float) or isinstance(live_value, bool):
            raise ValidationError("The live suggestion has a non-numeric value.")
        if float(live_value) != float(suggested_value):
            raise ValidationError(
                "The suggested value no longer matches the live feedback "
                "suggestion — dispositions changed since the summary was read. "
                "Re-run the feedback summary and approve the current suggestion."
            )
        if parameter == "structuring_floor_pct":
            if not 0 < float(suggested_value) < 1:
                raise ValidationError("structuring_floor_pct must be between 0 and 1.")
            stored_value: Any = float(suggested_value)
        elif parameter in ("date_proximity_days", "window_days"):
            days = int(suggested_value)
            if days != float(suggested_value) or not 1 <= days <= 30:
                raise ValidationError(f"{parameter} must be a whole number of days, 1–30.")
            stored_value = days
        else:
            raise ValidationError(f"Unknown tunable parameter {parameter!r}.")
        approved = await self._require_rule_configs().upsert(
            rule=rule, config={parameter: stored_value}, updated_by=actor_id
        )
        await self._audit.record(
            engagement_id=engagement_id,
            actor_id=actor_id,
            action="risk.rule_threshold_approved",
            subject_type="rule_config",
            subject_id=rule,
            before_state={"parameter": parameter, "value": live.get("current_value")},
            after_state={"parameter": parameter, "value": stored_value},
        )
        return approved

    async def list_transactions(self, engagement_id: str) -> list[Transaction]:
        return await self._transactions.list_for_engagement(engagement_id)

    async def get_data_quality_report(self, report_id: str) -> DataQualityReportRecord:
        report = await self._dq_reports.get(report_id) if self._dq_reports is not None else None
        if report is None:
            raise NotFoundError(f"Data-quality report {report_id} not found.")
        return report

    async def list_data_quality_reports(self, engagement_id: str) -> list[DataQualityReportRecord]:
        """No recorder wired (e.g. a test constructing the service with five arguments) means
        no reports were ever persisted — an empty list, not an error."""
        if self._dq_reports is None:
            return []
        return await self._dq_reports.list_for_engagement(engagement_id)

    async def scan_for_anomalies(
        self,
        *,
        engagement_id: str,
        structuring_threshold: Decimal = Decimal("10000"),
        employees: list[EmployeeRecord] | None = None,
    ) -> list[Anomaly]:
        """Runs the full rule engine over an engagement's current transactions and persists any
        newly-detected anomalies.

        The engine is six rules: Benford (population-level), duplicate-payment, threshold /
        round-dollar, split-payment, and vendor-employee match (see
        ``application/rule_catalog.py`` for each rule's definition, threshold, and
        expected false-positive rate). ``employees`` is the roster the
        vendor-employee rule matches against — when ``None`` the sample-data
        roster is used, so the demo engagement's planted Keystone match is
        caught; pass an explicit empty list to run the scan with no roster, in
        which case the vendor-employee rule reports no data rather than a
        clearance.

        Idempotent with respect to what's already outstanding: a candidate that matches an
        existing, still-``open`` anomaly of the same type (and, where applicable, the same
        transaction) is skipped rather than re-flagged — re-running a scan after importing more
        transactions surfaces only genuinely new findings, not duplicates of ones already awaiting
        review.
        """
        transactions = await self._transactions.list_for_engagement(engagement_id)
        if employees is None:
            employees = load_employee_roster()
        overrides = await self._rule_config_overrides()
        threshold, floor_pct, duplicate_window, split_window = self._threshold_params(
            overrides, structuring_threshold=structuring_threshold
        )

        candidates: list[AnomalyCandidate] = []
        benford = detect_benford_deviation(transactions)
        if benford is not None:
            candidates.append(benford)
        candidates.extend(
            detect_duplicate_payments(transactions, date_proximity_days=duplicate_window)
        )
        candidates.extend(
            detect_threshold_and_round_dollar(
                transactions,
                structuring_threshold=threshold,
                structuring_floor_pct=floor_pct,
            )
        )
        candidates.extend(
            detect_split_payments(
                transactions,
                structuring_threshold=threshold,
                structuring_floor_pct=floor_pct,
                window_days=split_window,
            )
        )
        candidates.extend(detect_vendor_employee_matches(transactions, employees))

        new_candidates = await self._filter_already_open(engagement_id, candidates)
        if not new_candidates:
            return []

        now = datetime.now(UTC)
        anomalies = [
            Anomaly(
                id=str(uuid.uuid4()),
                engagement_id=engagement_id,
                anomaly_type=c.anomaly_type,
                severity=c.severity,
                status=AnomalyStatus.OPEN,
                detected_at=now,
                transaction_id=c.transaction_id,
                details=c.details,
            )
            for c in new_candidates
        ]
        return await self._anomalies.bulk_create(anomalies)

    async def _filter_already_open(
        self, engagement_id: str, candidates: list[AnomalyCandidate]
    ) -> list[AnomalyCandidate]:
        types_present = {c.anomaly_type for c in candidates}
        already_open: set[tuple[AnomalyType, str | None]] = set()
        for anomaly_type in types_present:
            existing = await self._anomalies.list_open_by_type_for_engagement(
                engagement_id=engagement_id, anomaly_type=anomaly_type
            )
            already_open.update((a.anomaly_type, a.transaction_id) for a in existing)
        return [c for c in candidates if (c.anomaly_type, c.transaction_id) not in already_open]

    async def list_anomalies(self, engagement_id: str) -> list[Anomaly]:
        return await self._anomalies.list_for_engagement(engagement_id)

    async def get_anomaly(self, anomaly_id: str) -> Anomaly:
        anomaly = await self._anomalies.get(anomaly_id)
        if anomaly is None:
            raise NotFoundError(f"Anomaly {anomaly_id} not found.")
        return anomaly

    async def disposition_anomaly(
        self,
        *,
        anomaly_id: str,
        status: AnomalyStatus,
        reviewed_by: str,
        reason: str | None = None,
    ) -> Anomaly:
        """Dispositions an anomaly, recording the auditor's reason alongside the
        status — the reason is what makes a dismissal auditable later, and it is
        the input the feedback loop reads when it proposes threshold changes.
        A reason is required by the API schema for dismissals; the service
        itself stores whatever reason it is given (including None for a bare
        confirmation) and always writes it into the audit event. A dismissal
        without a reason is rejected here: a dismissed flag with no documented
        reason is not auditable, and the feedback loop reads reasons."""
        anomaly = await self._anomalies.get(anomaly_id)
        if anomaly is None:
            raise NotFoundError(f"Anomaly {anomaly_id} not found.")
        if anomaly.status != AnomalyStatus.OPEN:
            raise InvalidAnomalyTransitionError(
                f"Anomaly {anomaly_id} is already {anomaly.status.value}, not awaiting disposition."
            )
        if status is AnomalyStatus.FALSE_POSITIVE and (reason is None or not reason.strip()):
            raise ValidationError(
                "Dismissing an anomaly requires a reason — a dismissed flag "
                "without a documented reason is not auditable."
            )

        reviewed_at = datetime.now(UTC)
        await self._anomalies.update_disposition(
            anomaly_id=anomaly_id,
            status=status,
            reviewed_by=reviewed_by,
            reviewed_at=reviewed_at,
            disposition_reason=reason,
        )
        updated = await self._anomalies.get(anomaly_id)
        assert updated is not None  # just written above, in the same transaction

        await self._audit.record(
            engagement_id=anomaly.engagement_id,
            actor_id=reviewed_by,
            action=f"anomaly.{status.value}",
            subject_type="anomaly",
            subject_id=anomaly_id,
            before_state={"status": anomaly.status.value},
            after_state={"status": status.value, "disposition_reason": reason},
        )
        return updated

    async def compute_risk_scores(self, *, engagement_id: str) -> list[RiskScore]:
        """Runs the full ensemble over an engagement's transactions and persists one composite
        :class:`RiskScore` per transaction.

        Every signal source is best-effort, not a hard prerequisite: an engagement with fewer
        transactions than the ML minimum sample size (``ml_signals.py``) still gets rule-engine-
        and graph-only scores; a transaction with no vendor name has no graph-centrality signal;
        an engagement that never called ``POST .../knowledge-graph/resolve`` gets no
        graph-centrality signal at all (an empty vendor-count map, not an error) — and the same
        applies when the Neo4j centrality lookup itself fails (outage, timeout): scoring
        degrades to rule-engine + ML-only scores and logs a warning, it never aborts. See
        ``combine_signals``'s own docstring for how partial signals are handled. Idempotent:
        recomputing under the same fixed score version refreshes each transaction's row via
        ``RiskScoreRepository.bulk_upsert``.
        """
        transactions = await self._transactions.list_for_engagement(engagement_id)
        if not transactions:
            return []

        anomalies = await self._anomalies.list_for_engagement(engagement_id)
        max_severity_by_transaction: dict[str, AnomalySeverity] = {}
        for anomaly in anomalies:
            if anomaly.transaction_id is None:
                continue
            current = max_severity_by_transaction.get(anomaly.transaction_id)
            if current is None or _SEVERITY_RANK[anomaly.severity] > _SEVERITY_RANK[current]:
                max_severity_by_transaction[anomaly.transaction_id] = anomaly.severity

        features = build_feature_matrix(transactions)
        isolation_forest_scores = compute_isolation_forest_scores(features)
        hdbscan_noise_flags = compute_hdbscan_noise_flags(features)
        # The graph-centrality signal is best-effort, not a hard prerequisite: Neo4j is a
        # separate store from Postgres, and a Neo4j outage (or an engagement that never ran
        # vendor resolution) must degrade risk scoring to rule-engine + ML-only scores,
        # never fail the whole computation — a real person scores every transaction even
        # when the knowledge graph is down. Previously this call was unguarded, so a Neo4j
        # error aborted `compute_risk_scores` outright, contradicting this method's own
        # docstring.
        try:
            vendor_transaction_counts = await self._vendor_centrality.get_vendor_transaction_counts(
                engagement_id=engagement_id
            )
        except Exception as exc:
            logger.warning(
                "risk_score_vendor_centrality_unavailable",
                engagement_id=engagement_id,
                error=str(exc),
            )
            vendor_transaction_counts = {}

        now = datetime.now(UTC)
        # The active registry version supplies the weights and the version
        # string stamped on every score. Without a registry (old callers, or
        # a database whose migration never seeded v1) scoring falls back to
        # the hardcoded v1 weights — the pre-Phase-4 behaviour — and logs it,
        # so a missing registry degrades to the old behaviour instead of
        # failing every score run.
        active_version = (
            await self._model_versions.get_active() if self._model_versions is not None else None
        )
        if active_version is not None:
            weights = dict(active_version.weights)
            score_version = active_version.version
        else:
            logger.warning("risk_score_no_active_model_version", engagement_id=engagement_id)
            weights = None
            score_version = _CURRENT_SCORE_VERSION
        scores = []
        for txn in transactions:
            vendor = normalized_vendor_name(txn)
            vendor_count = vendor_transaction_counts.get(vendor) if vendor is not None else None
            combined = combine_signals(
                rule_engine_max_severity=max_severity_by_transaction.get(txn.id),
                isolation_forest_score=isolation_forest_scores.get(txn.id),
                hdbscan_is_noise=hdbscan_noise_flags.get(txn.id),
                vendor_transaction_count=vendor_count,
                weights=weights,
            )
            scores.append(
                RiskScore(
                    id=str(uuid.uuid4()),
                    engagement_id=engagement_id,
                    subject_type="transaction",
                    subject_id=txn.id,
                    score=combined.score,
                    score_version=score_version,
                    contributing_factors=combined.contributing_factors,
                    computed_at=now,
                )
            )
        return await self._risk_scores.bulk_upsert(scores)

    async def list_risk_scores(self, engagement_id: str) -> list[RiskScore]:
        return await self._risk_scores.list_for_engagement(engagement_id)
