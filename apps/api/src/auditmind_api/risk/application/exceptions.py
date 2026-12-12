"""Risk-specific exceptions, built on the shared RFC 7807 error hierarchy."""

from __future__ import annotations

from fastapi import status

from auditmind_api.risk.application.data_quality import DataQualityReport
from auditmind_api.shared.errors import AuditMindError, ValidationError


class InvalidTransactionRecordsError(ValidationError):
    """Raised when a transaction import batch fails the data-quality checks in
    ``risk/application/data_quality.py`` — the same 422 the shared ``ValidationError``
    maps to, carrying the full per-record report so the caller can fix exactly the
    records that failed instead of guessing from a bare message."""

    type_slug = "invalid-transaction-records"
    title = "Transaction records failed data-quality checks"

    def __init__(self, report: DataQualityReport) -> None:
        self.report = report
        super().__init__(detail=report.summary())


class InvalidAnomalyTransitionError(AuditMindError):
    """Raised when dispositioning an anomaly that isn't currently ``open`` — the same "disposed
    exactly once" discipline ``reporting.findings`` enforces, applied here to true/false-positive
    review."""

    type_slug = "invalid-anomaly-transition"
    title = "Anomaly is not awaiting disposition"
    status_code = status.HTTP_409_CONFLICT


class TransactionFileImportError(ValidationError):
    """Raised for a single bad row (or an unreadable file) during CSV/XLSX
    import — the same 422 as the shared ``ValidationError``. The service
    catches the per-row form and records it as a ``RejectedFileRow`` instead
    of failing the whole import; the file-level form (undecodable, unopenable)
    fails the request outright."""

    type_slug = "transaction-file-import"
    title = "Transaction file could not be imported"
