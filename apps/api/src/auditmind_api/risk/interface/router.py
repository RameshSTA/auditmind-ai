"""HTTP routes for the risk bounded context — transactions, anomaly scanning, and risk scoring."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request, UploadFile

from auditmind_api.identity.domain.entities import EngagementMembership, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.risk.application.anomaly_explanations import (
    cost_of_waiting_for_anomaly,
    verbalise_explanation,
)
from auditmind_api.risk.application.model_validation import ModelValidationResult
from auditmind_api.risk.application.rules import EmployeeRecord
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import (
    Anomaly,
    AnomalyExplanation,
    AnomalySeverity,
    AnomalyStatus,
    DataQualityReportRecord,
    EndpointStatus,
    ExperimentRun,
    ExperimentStatus,
    ModelEndpoint,
    ModelVersion,
    RiskScore,
    RiskScoreExplanation,
    Transaction,
)
from auditmind_api.risk.interface.dependencies import (
    get_risk_service,
    require_experimental_features,
)
from auditmind_api.risk.interface.schemas import (
    ApproveThresholdSuggestionRequest,
    CompleteExperimentRequest,
    CreateEndpointRequest,
    CreateExperimentRequest,
    CreateModelVersionRequest,
    DispositionAnomalyRequest,
    ImportTransactionsRequest,
    LogExperimentMetricsRequest,
    PlaygroundRequest,
    ScanRequest,
    SetEndpointStatusRequest,
    SetVerbalisationSettingsRequest,
    transaction_record_to_service_input,
)
from auditmind_api.shared.errors import NotFoundError, ValidationError
from auditmind_api.shared.metrics import anomalies_detected_total, risk_scores_computed_total
from auditmind_api.shared.roles import (
    CAN_AUTHOR_FINDINGS,
    CAN_DISPOSITION_FINDINGS,
    CAN_MANAGE_AI_SETTINGS,
    CAN_READ_FINDINGS,
)
from auditmind_api.shared.settings import Settings, get_settings

router = APIRouter(tags=["risk"])


def _transaction_response(transaction: Transaction) -> dict[str, object]:
    return {
        "id": transaction.id,
        "engagement_id": transaction.engagement_id,
        "source_system": transaction.source_system,
        "amount": str(transaction.amount),
        "currency": transaction.currency,
        "transaction_date": transaction.transaction_date.isoformat(),
    }


def _anomaly_response(
    anomaly: Anomaly, *, transaction_dates: dict[str, date] | None = None
) -> dict[str, object]:
    """Adds the ACFE-benchmark cost of waiting (Wave 8, extending the Wave 2
    monitoring figure to every anomaly): months undetected × $9,900/month,
    from the linked transaction's date. ``transaction_dates`` is the
    engagement's transaction map, fetched once per request by the caller —
    without it the figure is ``None`` rather than invented."""
    transaction_date = None
    if transaction_dates is not None and anomaly.transaction_id is not None:
        transaction_date = transaction_dates.get(anomaly.transaction_id)
    return {
        "id": anomaly.id,
        "engagement_id": anomaly.engagement_id,
        "anomaly_type": anomaly.anomaly_type.value,
        "severity": anomaly.severity.value,
        "status": anomaly.status.value,
        "transaction_id": anomaly.transaction_id,
        "details": anomaly.details,
        "reviewed_by": anomaly.reviewed_by,
        "disposition_reason": anomaly.disposition_reason,
        "cost_of_waiting": (
            cost_of_waiting_for_anomaly(
                transaction_date=transaction_date, detected_at=anomaly.detected_at
            )
            if transaction_date is not None or anomaly.transaction_id is None
            else None
        ),
    }


async def _transaction_dates(risk_service: RiskService, engagement_id: str) -> dict[str, date]:
    transactions = await risk_service.list_transactions(engagement_id)
    return {t.id: t.transaction_date for t in transactions}


def _risk_score_response(score: RiskScore) -> dict[str, object]:
    return {
        "id": score.id,
        "engagement_id": score.engagement_id,
        "subject_type": score.subject_type,
        "subject_id": score.subject_id,
        "score": str(score.score),
        "score_version": score.score_version,
        "contributing_factors": score.contributing_factors,
        "computed_at": score.computed_at.isoformat(),
    }


def _data_quality_report_response(report: DataQualityReportRecord) -> dict[str, object]:
    return {
        "id": report.id,
        "engagement_id": report.engagement_id,
        "batch_id": report.batch_id,
        "total_records": report.total_records,
        "error_count": report.error_count,
        "warning_count": report.warning_count,
        "is_valid": report.is_valid,
        "issues": list(report.issues),
        "created_by": report.created_by,
        "created_at": report.created_at.isoformat(),
    }


@router.post("/v1/engagements/{engagement_id}/transactions", status_code=201)
async def import_transactions(
    body: ImportTransactionsRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    db_user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    """Bulk-imports transaction records — the only path transaction data enters the platform
    until a real ERP connector exists.
    """
    records = [transaction_record_to_service_input(r) for r in body.transactions]
    transactions = await risk_service.import_transactions(
        engagement_id=membership.engagement_id, records=records, created_by=db_user.id
    )
    return [_transaction_response(t) for t in transactions]


@router.get("/v1/engagements/{engagement_id}/transactions")
async def list_transactions(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    transactions = await risk_service.list_transactions(membership.engagement_id)
    return [_transaction_response(t) for t in transactions]


@router.post("/v1/engagements/{engagement_id}/transactions/import-file", status_code=201)
async def import_transactions_file(
    request: Request,
    file: UploadFile,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    db_user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    """Imports AP transactions from an uploaded CSV or XLSX file — the working
    file-ingestion path (Phase 1, item 9), until a live Xero/MYOB sync exists.

    Required columns: vendor, invoice_no, date, amount, bank_account
    (case-insensitive; common aliases accepted). Optional: currency (default
    USD), description. Valid rows import through the same data-quality checks
    as the JSON endpoint; rejected rows are reported with reasons instead of
    failing the whole file; rows duplicating transactions already in the
    engagement are rejected as duplicates. The import is audit-logged
    (``risk.transaction_file_imported``) by the service.
    """
    content_length_header = request.headers.get("content-length")
    if content_length_header and int(content_length_header) > settings.max_upload_size_bytes:
        raise ValidationError(
            f"File exceeds the maximum upload size of {settings.max_upload_size_bytes} bytes."
        )
    content = await file.read()
    if len(content) > settings.max_upload_size_bytes:
        raise ValidationError(
            f"File exceeds the maximum upload size of {settings.max_upload_size_bytes} bytes."
        )
    result = await risk_service.import_transaction_file(
        engagement_id=membership.engagement_id,
        filename=file.filename or "unnamed",
        content=content,
        created_by=db_user.id,
    )
    return {
        "filename": result.filename,
        "total_rows": result.total_rows,
        "imported_count": result.imported_count,
        "rejected_rows": [
            {"row_number": row.row_number, "reason": row.reason} for row in result.rejected_rows
        ],
    }


@router.get("/v1/engagements/{engagement_id}/risk/rules")
async def get_rule_catalog(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """The rule catalog with measured performance: every rule's definition,
    threshold, population and expected false-positive rate, merged with the
    standing evaluation's precision/recall where the rule is measurable —
    measured against the labelled sample set, not this engagement's own
    ground truth (no per-engagement labels store exists), plus the Benford
    observation (fired/not, MAD, sample size) with its reliability note.
    Benford is never given a precision/recall: it is population-level and
    unreliable under ~1,000 records, and the response says so. The response
    carries ``labels_available`` / ``roster_available`` next to the numbers
    so a reader can tell whether they were measured at all."""
    return await risk_service.rule_catalog(membership.engagement_id)


@router.get("/v1/engagements/{engagement_id}/risk/standing-eval")
async def get_standing_eval(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """The standing rule-engine evaluation: per-rule precision/recall for
    duplicate-payment, threshold-structuring, round-dollar and
    vendor-employee-match detection, scored against the labelled sample set
    (``sample-data/eval-labels.json``), plus the split-payment flagged count
    (not measurable — no planted scenario) and the population-level Benford
    observation. Computed live over this engagement's real transactions — the
    flagged counts are always current. The precision/recall numbers are
    measured against the demo labels, never this engagement's own ground
    truth (no per-engagement labels store exists); the response carries
    ``labels_available`` / ``roster_available`` next to them, and a zero
    denominator reports ``null`` rather than a 1.0 from no data. An
    engagement without the labelled transactions reports
    ``labels_available: false`` and raw counts only, never invented
    precision/recall."""
    result = await risk_service.standing_eval(membership.engagement_id)
    return result.to_dict()


@router.post("/v1/engagements/{engagement_id}/risk/scan", status_code=201)
async def scan_for_anomalies(
    body: ScanRequest = ScanRequest(),
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    """Runs the rule engine (Benford's Law, duplicate-payment matching, threshold/round-dollar
    detection, split-payment detection, vendor-employee bank-account matching) over the
    engagement's current transactions.

    Idempotent with respect to what's already open — see ``RiskService.scan_for_anomalies``'s
    docstring. Returns only the newly-created anomalies, not the full outstanding set (use
    ``GET .../anomalies`` for that). ``body.employees`` optionally supplies the employee
    roster for the vendor-employee rule; omitted, the sample-data roster is used.
    """
    employees = (
        [EmployeeRecord(name=e.name, bank_account=e.bank_account) for e in body.employees]
        if body.employees is not None
        else None
    )
    anomalies = await risk_service.scan_for_anomalies(
        engagement_id=membership.engagement_id,
        structuring_threshold=body.structuring_threshold,
        employees=employees,
    )
    for anomaly in anomalies:
        anomalies_detected_total.add(1, {"anomaly_type": anomaly.anomaly_type.value})
    transaction_dates = await _transaction_dates(risk_service, membership.engagement_id)
    return [_anomaly_response(a, transaction_dates=transaction_dates) for a in anomalies]


@router.get("/v1/engagements/{engagement_id}/anomalies")
async def list_anomalies(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    anomalies = await risk_service.list_anomalies(membership.engagement_id)
    transaction_dates = await _transaction_dates(risk_service, membership.engagement_id)
    return [_anomaly_response(a, transaction_dates=transaction_dates) for a in anomalies]


@router.get("/v1/engagements/{engagement_id}/anomalies/{anomaly_id}")
async def get_anomaly(
    anomaly_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    anomaly = await risk_service.get_anomaly(anomaly_id)
    transaction_dates = await _transaction_dates(risk_service, membership.engagement_id)
    return _anomaly_response(anomaly, transaction_dates=transaction_dates)


def _anomaly_explanation_response(
    explanation: AnomalyExplanation,
    llm_verbalisation: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "anomaly_id": explanation.anomaly_id,
        "engagement_id": explanation.engagement_id,
        "anomaly_type": explanation.anomaly_type.value,
        "severity": explanation.severity.value,
        "status": explanation.status.value,
        "transaction_id": explanation.transaction_id,
        "summary": explanation.summary,
        # The deterministic verbalisation: summary + drivers, each cited as
        # [driver:<id>]. No LLM is involved, so no reason can be invented.
        "verbalisation": verbalise_explanation(explanation),
        # The LLM leg, only when the caller asked for it (?llm=true): the
        # model's text when it produced a valid one, else None with the
        # abstention reason — the deterministic verbalisation above stays
        # the fallback either way. None when not requested.
        "llm_verbalisation": llm_verbalisation,
        "drivers": [
            {
                "driver_id": driver.driver_id,
                "label": driver.label,
                "text": driver.text,
                "evidence": driver.evidence,
            }
            for driver in explanation.drivers
        ],
        "numbers": explanation.numbers,
        "source_links": [
            {
                "kind": link.kind,
                "subject_id": link.subject_id,
                "label": link.label,
            }
            for link in explanation.source_links
        ],
        "counter_evidence": list(explanation.counter_evidence),
        "confidence": explanation.confidence,
        "confidence_note": explanation.confidence_note,
        "cost_of_waiting": explanation.cost_of_waiting,
        "generated_at": explanation.generated_at.isoformat(),
    }


@router.get("/v1/engagements/{engagement_id}/anomalies/{anomaly_id}/explanation")
async def get_anomaly_explanation(
    anomaly_id: str,
    llm: bool = False,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
    db_user: User = Depends(get_current_db_user),
) -> dict[str, object]:
    """The Wave 8 anomaly explanation: plain-language summary, the
    engine-produced drivers with their numbers, links to the exact ledger
    lines, what would disprove it, and a confidence with a "why not
    higher/lower" note. Every driver comes from the rule engine, the ML
    ensemble, or ledger facts — an LLM verbalisation may only cite those
    driver ids (see ``validate_verbalisation``); the ``verbalisation``
    returned here is the deterministic, no-LLM one. The cost of waiting is
    the ACFE benchmark (months undetected × $9,900/month), labelled as a
    benchmark, never a prediction.

    With ``?llm=true`` the response also carries ``llm_verbalisation``:
    the LLM leg's attempt behind the per-engagement toggle — the model's
    text when it produced a valid one (citations and numbers re-validated
    here before showing), else an abstention with the reason, with the
    deterministic verbalisation as the fallback. The toggle defaults off;
    when it is off no model is called at all."""
    explanation = await risk_service.anomaly_explanation(
        anomaly_id, engagement_id=membership.engagement_id
    )
    llm_verbalisation: dict[str, object] | None = None
    if llm:
        llm_verbalisation = await risk_service.llm_verbalisation(
            explanation,
            engagement_id=membership.engagement_id,
            actor_id=str(db_user.id),
        )
    return _anomaly_explanation_response(explanation, llm_verbalisation)


@router.get("/v1/engagements/{engagement_id}/risk/verbalisation-settings")
async def get_verbalisation_settings(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """The engagement's LLM verbalisation toggle: whether the LLM leg may
    verbalise anomaly explanations, and whether a standing-eval re-run is
    pending since the setting last changed. Default off — no row means
    disabled."""
    settings = await risk_service.get_verbalisation_settings(membership.engagement_id)
    return {
        "engagement_id": settings.engagement_id,
        "llm_verbalisation_enabled": settings.llm_verbalisation_enabled,
        "enabled_by": settings.enabled_by,
        "enabled_at": (settings.enabled_at.isoformat() if settings.enabled_at else None),
        "eval_pending": settings.eval_pending,
    }


@router.post("/v1/engagements/{engagement_id}/risk/verbalisation-settings")
async def set_verbalisation_settings(
    body: SetVerbalisationSettingsRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_MANAGE_AI_SETTINGS)),
    db_user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Enables or disables the LLM verbalisation leg for the engagement
    (Auditor / Compliance Manager only). Every change flags the standing
    eval for re-run (``eval_pending``) and is recorded in the audit trail
    — the published eval numbers predate the new setting until the eval
    re-runs."""
    settings = await risk_service.set_verbalisation_settings(
        membership.engagement_id,
        enabled=body.llm_verbalisation_enabled,
        enabled_by=str(db_user.id),
    )
    return {
        "engagement_id": settings.engagement_id,
        "llm_verbalisation_enabled": settings.llm_verbalisation_enabled,
        "enabled_by": settings.enabled_by,
        "enabled_at": (settings.enabled_at.isoformat() if settings.enabled_at else None),
        "eval_pending": settings.eval_pending,
    }


@router.post("/v1/engagements/{engagement_id}/anomalies/{anomaly_id}/disposition")
async def disposition_anomaly(
    anomaly_id: str,
    body: DispositionAnomalyRequest,
    membership: EngagementMembership = Depends(
        require_engagement_member(*CAN_DISPOSITION_FINDINGS)
    ),
    db_user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """The human-review gate for anomalies — restricted to Auditor/Fraud Analyst. A
    dismissal requires a reason (enforced in the service); the reason is stored on the
    anomaly, written into the audit trail, and read by the feedback loop."""
    anomaly = await risk_service.disposition_anomaly(
        anomaly_id=anomaly_id,
        status=AnomalyStatus(body.status),
        reviewed_by=db_user.id,
        reason=body.reason,
    )
    transaction_dates = await _transaction_dates(risk_service, membership.engagement_id)
    return _anomaly_response(anomaly, transaction_dates=transaction_dates)


@router.post("/v1/engagements/{engagement_id}/risk/score", status_code=201)
async def compute_risk_scores(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    """Runs the full fraud-scoring ensemble — rule engine, Isolation Forest, HDBSCAN cohort
    clustering, and graph centrality — combined into one composite score per transaction. For
    best results, run ``POST .../knowledge-graph/resolve`` first so the graph-centrality signal
    has vendor data to read; scoring still runs without it, just with one fewer signal (see
    ``RiskService.compute_risk_scores``'s docstring). Idempotent: recomputing refreshes each
    transaction's score in place rather than accumulating duplicates."""
    scores = await risk_service.compute_risk_scores(engagement_id=membership.engagement_id)
    if scores:
        risk_scores_computed_total.add(len(scores))
    return [_risk_score_response(s) for s in scores]


@router.get("/v1/engagements/{engagement_id}/risk-scores")
async def list_risk_scores(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    scores = await risk_service.list_risk_scores(membership.engagement_id)
    return [_risk_score_response(s) for s in scores]


@router.get("/v1/engagements/{engagement_id}/data-quality-reports")
async def list_data_quality_reports(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    """Lists an engagement's persisted data-quality reports, newest first — one per import
    batch, valid or invalid. This is how a caller finds the report (and its ``batch_id``)
    for an import: the import response itself is unchanged (still just the transactions),
    so the report is retrieved here rather than inline."""
    reports = await risk_service.list_data_quality_reports(membership.engagement_id)
    return [_data_quality_report_response(r) for r in reports]


@router.get("/v1/engagements/{engagement_id}/data-quality-reports/{report_id}")
async def get_data_quality_report(
    report_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """One persisted data-quality report, including the per-record issues. A report from
    another engagement 404s rather than leaking its existence (the RLS policy on
    ``risk.data_quality_reports`` backs the same boundary at the database)."""
    report = await risk_service.get_data_quality_report(report_id)
    if report.engagement_id != membership.engagement_id:
        raise NotFoundError(f"Data-quality report {report_id} not found.")
    return _data_quality_report_response(report)


def _model_validation_response(result: ModelValidationResult) -> dict[str, object]:
    return {
        "transaction_count": result.transaction_count,
        "flagged_count": result.flagged_count,
        "isolation_forest": (
            {
                "roc_auc_mean": result.isolation_forest.roc_auc_mean,
                "roc_auc_std": result.isolation_forest.roc_auc_std,
                "precision_at_p90_mean": result.isolation_forest.precision_at_p90_mean,
                "recall_at_p90_mean": result.isolation_forest.recall_at_p90_mean,
                "fold_count": result.isolation_forest.fold_count,
            }
            if result.isolation_forest
            else None
        ),
        "hdbscan_stability": (
            {
                "noise_fraction_mean": result.hdbscan_stability.noise_fraction_mean,
                "noise_fraction_std": result.hdbscan_stability.noise_fraction_std,
                "cluster_count_mean": result.hdbscan_stability.cluster_count_mean,
                "resample_count": result.hdbscan_stability.resample_count,
            }
            if result.hdbscan_stability
            else None
        ),
        "baseline_combined_auc": result.baseline_combined_auc,
        "combiner_ablation": [
            {
                "signal_name": entry.signal_name,
                "auc_without_signal": entry.auc_without_signal,
                "delta": entry.delta,
            }
            for entry in result.combiner_ablation
        ],
    }


@router.get("/v1/engagements/{engagement_id}/risk/model-validation")
async def get_model_validation(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Cross-validated performance of the Isolation Forest / HDBSCAN signals plus a weighted-
    combiner ablation, computed live over this engagement's real transactions/anomalies/risk
    scores (``RiskService.validate_model``). Every field degrades to ``null`` rather than a
    fabricated number when there isn't yet enough real data to compute it meaningfully."""
    result = await risk_service.validate_model(membership.engagement_id)
    return _model_validation_response(result)


def _model_version_response(version: ModelVersion) -> dict[str, object]:
    return {
        "id": version.id,
        "version": version.version,
        "weights": version.weights,
        "is_active": version.is_active,
        "is_archived": version.is_archived,
        "notes": version.notes,
        "created_by": version.created_by,
        "created_at": version.created_at.isoformat(),
    }


@router.get(
    "/v1/engagements/{engagement_id}/risk/model-versions",
    dependencies=[Depends(require_experimental_features)],
)
async def list_model_versions(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    """The fraud-ensemble registry, newest first. Versions are global (one model
    for the whole deployment); the engagement in this path scopes the page and
    the audit context, not the data."""
    versions = await risk_service.list_model_versions()
    return [_model_version_response(v) for v in versions]


@router.post(
    "/v1/engagements/{engagement_id}/risk/model-versions",
    status_code=201,
    dependencies=[Depends(require_experimental_features)],
)
async def create_model_version(
    body: CreateModelVersionRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Register a new ensemble version (weights + version string). It starts
    inactive — it becomes the scoring version only via promote. The audit
    event is recorded in this engagement's trail (the engagement where the
    admin acted), because model versions themselves carry no engagement."""
    created = await risk_service.create_model_version(
        version=body.version,
        weights=body.weights,
        notes=body.notes,
        actor_id=user.id,
        engagement_id=membership.engagement_id,
    )
    return _model_version_response(created)


@router.post(
    "/v1/engagements/{engagement_id}/risk/model-versions/{version_id}/promote",
    dependencies=[Depends(require_experimental_features)],
)
async def promote_model_version(
    version_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Make this version the active one: the next ``compute_risk_scores`` run
    stamps its version string and weights on every score. The previously
    active version is deactivated in the same transaction (and can be
    re-promoted later — that is the rollback)."""
    promoted = await risk_service.promote_model_version(
        version_id=version_id, actor_id=user.id, engagement_id=membership.engagement_id
    )
    return _model_version_response(promoted)


@router.post(
    "/v1/engagements/{engagement_id}/risk/model-versions/{version_id}/archive",
    dependencies=[Depends(require_experimental_features)],
)
async def archive_model_version(
    version_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Archive a version: it stays in the registry (which weights produced
    which scores must stay auditable) but can no longer be promoted. The
    active version cannot be archived."""
    archived = await risk_service.archive_model_version(
        version_id=version_id, actor_id=user.id, engagement_id=membership.engagement_id
    )
    return _model_version_response(archived)


@router.get("/v1/engagements/{engagement_id}/risk/model-drift")
async def get_model_drift(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Score-distribution drift (PSI over quartiles) between the two most
    recent score versions with scores in this engagement. Empty shape — not an
    error — when there is nothing to compare yet."""
    drift = await risk_service.model_drift(membership.engagement_id)
    return {
        "older_version": drift.older_version,
        "newer_version": drift.newer_version,
        "older_count": drift.older_count,
        "newer_count": drift.newer_count,
        "older_mean": drift.older_mean,
        "newer_mean": drift.newer_mean,
        "psi": drift.psi,
        "buckets": [
            {
                "bucket": b.bucket,
                "expected_share": b.expected_share,
                "actual_share": b.actual_share,
                "psi_contribution": b.psi_contribution,
            }
            for b in drift.buckets
        ],
    }


@router.get("/v1/engagements/{engagement_id}/risk/model-calibration")
async def get_model_calibration(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Calibration: score deciles against the human-confirmed true-positive
    rate among flagged transactions in each decile. ``confirmed_rate`` is
    ``null`` for a decile with no flagged transactions (no evidence)."""
    calibration = await risk_service.model_calibration(membership.engagement_id)
    return {
        "score_version": calibration.score_version,
        "buckets": [
            {
                "bucket": b.bucket,
                "transaction_count": b.transaction_count,
                "flagged_count": b.flagged_count,
                "confirmed_rate": b.confirmed_rate,
            }
            for b in calibration.buckets
        ],
    }


# --------------------------------------------------------------- ML explanations + feedback


@router.get("/v1/engagements/{engagement_id}/risk-scores/{score_id}/ml-explanation")
async def get_ml_explanation(
    score_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Top-3 plain-English features behind one stored risk score — what about
    this transaction looked anomalous (e.g. "amount 4.2σ above vendor mean;
    vendor created 6 days before first payment"). Distinct from the
    per-signal explanation: this is per-feature."""
    explanation = await risk_service.ml_explanation(
        score_id, engagement_id=membership.engagement_id
    )
    return {
        "score_id": explanation.score_id,
        "engagement_id": explanation.engagement_id,
        "subject_type": explanation.subject_type,
        "subject_id": explanation.subject_id,
        "score": str(explanation.score),
        "score_version": explanation.score_version,
        "reasons": [
            {
                "rank": reason.rank,
                "feature": reason.feature,
                "text": reason.text,
                "evidence": reason.evidence,
            }
            for reason in explanation.reasons
        ],
        "computed_at": explanation.computed_at.isoformat(),
    }


@router.get("/v1/engagements/{engagement_id}/risk/feedback-summary")
async def get_feedback_summary(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """The feedback loop's read side: per-rule disposition counts and
    false-positive rates, plus the threshold suggestions those dispositions
    support. Suggestions are proposals only — thresholds never auto-adjust;
    approval is a separate human act below."""
    return await risk_service.feedback_summary(membership.engagement_id)


@router.post("/v1/engagements/{engagement_id}/risk/feedback-suggestions/approve")
async def approve_feedback_suggestion(
    body: ApproveThresholdSuggestionRequest,
    membership: EngagementMembership = Depends(
        require_engagement_member(*CAN_DISPOSITION_FINDINGS)
    ),
    db_user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Approves one live feedback suggestion and writes it into the rule-config
    store (audit-logged). The service recomputes the suggestion from the
    current dispositions and refuses a value that no longer matches — approve
    what the feedback loop actually proposed, nothing else. The next scan and
    standing eval honour the approved value."""
    approved = await risk_service.approve_threshold_suggestion(
        rule=body.rule,
        parameter=body.parameter,
        suggested_value=body.suggested_value,
        actor_id=db_user.id,
        engagement_id=membership.engagement_id,
    )
    return {
        "rule": approved.rule,
        "config": approved.config,
        "updated_by": approved.updated_by,
        "updated_at": approved.updated_at.isoformat(),
    }


@router.get("/v1/engagements/{engagement_id}/risk/rule-configs")
async def list_rule_configs(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    """Approved threshold overrides, one per rule that has any. An empty list
    means the engine runs entirely on its defaults — the rule-config store is
    written only through feedback-suggestion approval."""
    configs = await risk_service.list_rule_configs()
    return [
        {
            "rule": config.rule,
            "config": config.config,
            "updated_by": config.updated_by,
            "updated_at": config.updated_at.isoformat(),
        }
        for config in configs
    ]


# --------------------------------------------------------------- explainability


def _explanation_response(explanation: RiskScoreExplanation) -> dict[str, object]:
    return {
        "score_id": explanation.score_id,
        "engagement_id": explanation.engagement_id,
        "subject_type": explanation.subject_type,
        "subject_id": explanation.subject_id,
        "score": float(explanation.score),
        "score_version": explanation.score_version,
        "final_score": explanation.final_score,
        "contributions": [
            {
                "signal": c.signal,
                "value": c.value,
                "weight": c.weight,
                "weighted_contribution": c.weighted_contribution,
            }
            for c in explanation.contributions
        ],
        "computed_at": explanation.computed_at.isoformat(),
        "note": (
            "Contributions sum to the final score. Default weights are "
            "rule_engine 0.40, isolation_forest 0.30, hdbscan_cohort 0.15, "
            "graph_centrality 0.15; a registered model version may override them."
        ),
    }


@router.get("/v1/engagements/{engagement_id}/risk-scores/{score_id}/explanation")
async def get_risk_score_explanation(
    score_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Explainable score: the per-model contributions (0.40/0.30/0.15/0.15 by
    default) behind one stored risk score, summing to the final score."""
    explanation = await risk_service.get_risk_score_explanation(
        score_id, engagement_id=membership.engagement_id
    )
    return _explanation_response(explanation)


@router.post(
    "/v1/engagements/{engagement_id}/risk/playground",
    dependencies=[Depends(require_experimental_features)],
)
async def playground_score(
    body: PlaygroundRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """What-if Playground: score supplied ensemble signals through the real
    combiner (with optional weight overrides) and see the explanation. It
    scores signals, it does not run the ML models on a transaction."""
    explanation = await risk_service.playground_score(
        rule_severity=(AnomalySeverity(body.rule_severity) if body.rule_severity else None),
        isolation_forest_score=body.isolation_forest_score,
        hdbscan_is_noise=body.hdbscan_is_noise,
        vendor_transaction_count=body.vendor_transaction_count,
        weights=body.weights,
    )
    return _explanation_response(explanation)


# --------------------------------------------------------------- experiments


def _experiment_response(run: ExperimentRun) -> dict[str, object]:
    return {
        "id": run.id,
        "engagement_id": run.engagement_id,
        "name": run.name,
        "model_name": run.model_name,
        "model_version_id": run.model_version_id,
        "params": run.params,
        "metrics": run.metrics,
        "status": run.status.value,
        "created_by": run.created_by,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat() if run.updated_at else None,
    }


@router.post(
    "/v1/engagements/{engagement_id}/risk/experiments",
    status_code=201,
    dependencies=[Depends(require_experimental_features)],
)
async def create_experiment(
    body: CreateExperimentRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Starts an MLflow-style experiment run (params + metrics, stored)."""
    run = await risk_service.create_experiment(
        engagement_id=membership.engagement_id,
        name=body.name,
        model_name=body.model_name,
        model_version_id=body.model_version_id,
        params=body.params,
        metrics=body.metrics,
        actor_id=user.id,
    )
    return _experiment_response(run)


@router.get(
    "/v1/engagements/{engagement_id}/risk/experiments",
    dependencies=[Depends(require_experimental_features)],
)
async def list_experiments(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    runs = await risk_service.list_experiments(membership.engagement_id)
    return [_experiment_response(r) for r in runs]


@router.get(
    "/v1/engagements/{engagement_id}/risk/experiments/{run_id}",
    dependencies=[Depends(require_experimental_features)],
)
async def get_experiment(
    run_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    run = await risk_service.get_experiment(run_id, engagement_id=membership.engagement_id)
    return _experiment_response(run)


@router.post(
    "/v1/engagements/{engagement_id}/risk/experiments/{run_id}/metrics",
    dependencies=[Depends(require_experimental_features)],
)
async def log_experiment_metrics(
    run_id: str,
    body: LogExperimentMetricsRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Logs params/metrics to a running experiment (merge, never rewrite)."""
    run = await risk_service.log_experiment_metrics(
        run_id,
        engagement_id=membership.engagement_id,
        params=body.params,
        metrics=body.metrics,
        actor_id=user.id,
    )
    return _experiment_response(run)


@router.post(
    "/v1/engagements/{engagement_id}/risk/experiments/{run_id}/complete",
    dependencies=[Depends(require_experimental_features)],
)
async def complete_experiment(
    run_id: str,
    body: CompleteExperimentRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    run = await risk_service.complete_experiment(
        run_id,
        engagement_id=membership.engagement_id,
        status=ExperimentStatus(body.status),
        actor_id=user.id,
    )
    return _experiment_response(run)


# --------------------------------------------------------------- serving endpoints


def _endpoint_response(endpoint: ModelEndpoint) -> dict[str, object]:
    return {
        "id": endpoint.id,
        "engagement_id": endpoint.engagement_id,
        "name": endpoint.name,
        "model_version_id": endpoint.model_version_id,
        "status": endpoint.status.value,
        "url": endpoint.url,
        "created_by": endpoint.created_by,
        "created_at": endpoint.created_at.isoformat(),
        "updated_at": endpoint.updated_at.isoformat() if endpoint.updated_at else None,
    }


@router.post(
    "/v1/engagements/{engagement_id}/risk/serving-endpoints",
    status_code=201,
    dependencies=[Depends(require_experimental_features)],
)
async def create_endpoint(
    body: CreateEndpointRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Creates a serving endpoint for a registered model version. It starts
    ``creating`` with no URL — it is never advertised as live before it is."""
    endpoint = await risk_service.create_endpoint(
        engagement_id=membership.engagement_id,
        name=body.name,
        model_version_id=body.model_version_id,
        actor_id=user.id,
    )
    return _endpoint_response(endpoint)


@router.get(
    "/v1/engagements/{engagement_id}/risk/serving-endpoints",
    dependencies=[Depends(require_experimental_features)],
)
async def list_endpoints(
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> list[dict[str, object]]:
    endpoints = await risk_service.list_endpoints(membership.engagement_id)
    return [_endpoint_response(e) for e in endpoints]


@router.get(
    "/v1/engagements/{engagement_id}/risk/serving-endpoints/{endpoint_id}",
    dependencies=[Depends(require_experimental_features)],
)
async def get_endpoint(
    endpoint_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_READ_FINDINGS)),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    endpoint = await risk_service.get_endpoint(endpoint_id, engagement_id=membership.engagement_id)
    return _endpoint_response(endpoint)


@router.post(
    "/v1/engagements/{engagement_id}/risk/serving-endpoints/{endpoint_id}/status",
    dependencies=[Depends(require_experimental_features)],
)
async def set_endpoint_status(
    endpoint_id: str,
    body: SetEndpointStatusRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Moves an endpoint through its lifecycle. Going active requires a
    deployment URL; a failed endpoint is terminal."""
    endpoint = await risk_service.set_endpoint_status(
        endpoint_id,
        engagement_id=membership.engagement_id,
        status=EndpointStatus(body.status),
        url=body.url,
        actor_id=user.id,
    )
    return _endpoint_response(endpoint)


@router.delete(
    "/v1/engagements/{engagement_id}/risk/serving-endpoints/{endpoint_id}",
    dependencies=[Depends(require_experimental_features)],
)
async def delete_endpoint(
    endpoint_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_AUTHOR_FINDINGS)),
    user: User = Depends(get_current_db_user),
    risk_service: RiskService = Depends(get_risk_service),
) -> dict[str, object]:
    """Deletes an endpoint. An active endpoint must be deactivated first."""
    await risk_service.delete_endpoint(
        endpoint_id, engagement_id=membership.engagement_id, actor_id=user.id
    )
    return {"deleted": True, "id": endpoint_id}
