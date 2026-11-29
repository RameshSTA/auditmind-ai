"""Unit tests for data-quality report persistence — RiskService records one report per
import batch (valid or invalid) against the ``DataQualityReportRecorder`` port, using
in-memory fakes (no database)."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from auditmind_api.risk.application.exceptions import InvalidTransactionRecordsError
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import DataQualityReportRecord
from auditmind_api.shared.errors import NotFoundError
from tests.unit.test_risk_service import (
    FakeAnomalyRepository,
    FakeAuditTrailRecorder,
    FakeRiskScoreRepository,
    FakeTransactionRepository,
    FakeVendorCentralitySource,
    transaction_record,
)


class FakeDataQualityReportRecorder:
    def __init__(self) -> None:
        self.reports: dict[str, DataQualityReportRecord] = {}

    async def record(self, report: DataQualityReportRecord) -> DataQualityReportRecord:
        self.reports[report.id] = report
        return report

    async def get(self, report_id: str) -> DataQualityReportRecord | None:
        return self.reports.get(report_id)

    async def list_for_engagement(self, engagement_id: str) -> list[DataQualityReportRecord]:
        return [r for r in self.reports.values() if r.engagement_id == engagement_id]


def make_service(
    recorder: FakeDataQualityReportRecorder | None = None,
) -> tuple[RiskService, FakeTransactionRepository, FakeDataQualityReportRecorder | None]:
    transaction_repo = FakeTransactionRepository()
    service = RiskService(
        transaction_repository=transaction_repo,
        anomaly_repository=FakeAnomalyRepository(),
        audit_recorder=FakeAuditTrailRecorder(),
        risk_score_repository=FakeRiskScoreRepository(),
        vendor_centrality_source=FakeVendorCentralitySource(),
        data_quality_report_recorder=recorder,
    )
    return service, transaction_repo, recorder


async def test_valid_batch_persists_a_valid_report_before_importing() -> None:
    recorder = FakeDataQualityReportRecorder()
    service, transaction_repo, _ = make_service(recorder)

    result = await service.import_transactions(
        engagement_id="eng-1",
        records=[transaction_record(amount="500.00", transaction_date=date(2026, 1, 1))],
        created_by="user-1",
    )

    assert len(result) == 1
    assert len(transaction_repo.transactions) == 1
    assert len(recorder.reports) == 1
    report = next(iter(recorder.reports.values()))
    assert report.engagement_id == "eng-1"
    assert report.total_records == 1
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.is_valid is True
    assert report.issues == ()
    assert report.created_by == "user-1"
    uuid.UUID(report.batch_id)  # a real UUID, generated per import


async def test_invalid_batch_persists_an_invalid_report_before_raising() -> None:
    """A failed import is still auditable: the report is written before the 422 is raised,
    and no transaction row is written."""
    recorder = FakeDataQualityReportRecorder()
    service, transaction_repo, _ = make_service(recorder)
    records = [
        transaction_record(amount="500.00", transaction_date=date(2026, 1, 1)),
        {"currency": "USD", "source_system": "manual_import"},  # no amount, date, payload
    ]

    with pytest.raises(InvalidTransactionRecordsError):
        await service.import_transactions(
            engagement_id="eng-1", records=records, created_by="user-1"
        )

    assert len(transaction_repo.transactions) == 0
    assert len(recorder.reports) == 1
    report = next(iter(recorder.reports.values()))
    assert report.total_records == 2
    assert report.error_count >= 1
    assert report.is_valid is False
    assert any(
        issue["record_index"] == 1 and issue["field"] == "amount"
        for issue in report.issues
    )
    assert all(
        set(issue) == {"record_index", "field", "code", "severity", "message"}
        for issue in report.issues
    )


async def test_warning_only_batch_persists_warnings_and_still_imports() -> None:
    recorder = FakeDataQualityReportRecorder()
    service, transaction_repo, _ = make_service(recorder)
    record = transaction_record(amount="500.00", transaction_date=date(2026, 1, 1))

    result = await service.import_transactions(
        engagement_id="eng-1", records=[record, dict(record)], created_by="user-1"
    )

    assert len(result) == 2
    assert len(recorder.reports) == 1
    report = next(iter(recorder.reports.values()))
    assert report.is_valid is True
    assert report.warning_count >= 1  # the in-batch duplicate is a warning, not an error
    assert any(issue["code"] == "duplicate_record" for issue in report.issues)


async def test_import_without_a_recorder_still_works_and_lists_no_reports() -> None:
    # Backward compatibility: the original five-argument construction persists nothing
    # and changes nothing about the import itself.
    service, transaction_repo, _ = make_service(None)

    result = await service.import_transactions(
        engagement_id="eng-1",
        records=[transaction_record(amount="500.00", transaction_date=date(2026, 1, 1))],
        created_by="user-1",
    )

    assert len(result) == 1
    assert await service.list_data_quality_reports("eng-1") == []
    with pytest.raises(NotFoundError):
        await service.get_data_quality_report(str(uuid.uuid4()))


async def test_get_and_list_data_quality_reports_are_scoped_to_the_engagement() -> None:
    recorder = FakeDataQualityReportRecorder()
    service, _, _ = make_service(recorder)
    await service.import_transactions(
        engagement_id="eng-1",
        records=[transaction_record(amount="500.00", transaction_date=date(2026, 1, 1))],
        created_by="user-1",
    )
    await service.import_transactions(
        engagement_id="eng-2",
        records=[transaction_record(amount="600.00", transaction_date=date(2026, 1, 1))],
        created_by="user-1",
    )

    reports = await service.list_data_quality_reports("eng-1")

    assert len(reports) == 1
    assert reports[0].engagement_id == "eng-1"
    assert await service.get_data_quality_report(reports[0].id) == reports[0]
    assert reports[0].batch_id != (
        await service.list_data_quality_reports("eng-2")
    )[0].batch_id  # one batch_id per import
    with pytest.raises(NotFoundError):
        await service.get_data_quality_report(str(uuid.uuid4()))
