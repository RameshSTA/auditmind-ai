"""Request bodies for the Risk context's routes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TransactionRecord(BaseModel):
    """Extra fields (e.g. ``vendor_name``, used by the duplicate-payment rule — see
    ``risk/domain/entities.py``'s ``Transaction.raw_payload`` docstring) are preserved, not
    rejected — ``raw_payload`` exists specifically to keep the original ERP record verbatim."""

    model_config = ConfigDict(extra="allow")

    amount: Decimal
    currency: str = "USD"
    source_system: str = "manual_import"
    transaction_date: date


class ImportTransactionsRequest(BaseModel):
    transactions: list[TransactionRecord] = Field(min_length=1)


class ScanRequest(BaseModel):
    structuring_threshold: Decimal = Decimal("10000")
    # Optional employee roster for the vendor-employee match rule — each entry
    # is a name plus a bank account. When omitted the scan uses the sample-data
    # roster (demo data); pass an explicit empty list to run with no roster.
    employees: list[EmployeeRosterEntry] | None = None


class EmployeeRosterEntry(BaseModel):
    """One row of the employee roster supplied with a scan or a graph-test run."""

    name: str = Field(min_length=1, max_length=200)
    bank_account: str = Field(min_length=1, max_length=100)


class DispositionAnomalyRequest(BaseModel):
    """Only the two terminal dispositions are accepted — ``open`` is a starting state, never a
    target a caller sets it back to. ``reason`` is the auditor's reason for the disposition;
    required for a dismissal (a dismissed flag without a reason is not auditable), optional
    for a confirmation."""

    status: Literal["true_positive", "false_positive"]
    reason: str | None = Field(default=None, max_length=500)


class ApproveThresholdSuggestionRequest(BaseModel):
    """Approves one live feedback suggestion. The service recomputes the suggestion from the
    current dispositions and refuses a value that no longer matches — the caller must have
    read the feedback summary first, not invented a value."""

    rule: str = Field(min_length=1, max_length=64)
    parameter: str = Field(min_length=1, max_length=64)
    suggested_value: float | int


class CreateModelVersionRequest(BaseModel):
    """A new fraud-ensemble version. ``weights`` must carry exactly the four
    combiner signals; the service validates keys, ranges, and the sum."""

    version: str = Field(min_length=1, max_length=32)
    weights: dict[str, float]
    notes: str | None = None


def transaction_record_to_service_input(record: TransactionRecord) -> dict[str, Any]:
    """Splits a validated request record into what ``RiskService.import_transactions`` needs:
    typed domain fields plus a JSON-safe ``raw_payload`` snapshot of exactly what was submitted."""
    return {
        "amount": record.amount,
        "currency": record.currency,
        "source_system": record.source_system,
        "transaction_date": record.transaction_date,
        "raw_payload": record.model_dump(mode="json"),
    }


class CreateExperimentRequest(BaseModel):
    """A new MLflow-style experiment run."""

    name: str = Field(min_length=1, max_length=200)
    model_name: str = Field(min_length=1, max_length=200)
    model_version_id: str | None = None
    params: dict[str, Any] = {}
    metrics: dict[str, Any] = {}


class LogExperimentMetricsRequest(BaseModel):
    """Metrics/params logged to a running experiment. Metrics must be numeric;
    the service validates and rejects anything else."""

    params: dict[str, Any] = {}
    metrics: dict[str, Any] = {}


class CompleteExperimentRequest(BaseModel):
    status: Literal["completed", "failed"]


class CreateEndpointRequest(BaseModel):
    """A new serving endpoint for one registered model version."""

    name: str = Field(min_length=1, max_length=200)
    model_version_id: str = Field(min_length=1)


class SetEndpointStatusRequest(BaseModel):
    status: Literal["active", "inactive", "failed"]
    url: str | None = None


class SetVerbalisationSettingsRequest(BaseModel):
    """Enables or disables the LLM verbalisation leg for the engagement's
    anomaly explanations. Every change flags the standing eval for re-run
    (``eval_pending``) and is recorded in the audit trail."""

    llm_verbalisation_enabled: bool


class PlaygroundRequest(BaseModel):
    """What-if inputs for the fraud-ensemble combiner. Every signal is
    optional — omitted signals are excluded (renormalised), exactly as the
    combiner treats a transaction with no signal for that measure."""

    rule_severity: Literal["low", "medium", "high", "critical"] | None = None
    isolation_forest_score: float | None = Field(default=None, ge=0, le=100)
    hdbscan_is_noise: bool | None = None
    vendor_transaction_count: int | None = Field(default=None, ge=0)
    weights: dict[str, float] | None = None
