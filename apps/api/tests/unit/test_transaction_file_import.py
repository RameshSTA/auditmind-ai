"""Unit tests for CSV/Excel transaction file import (Phase 1, item 9).

Parser tests run against real CSV bytes and a real .xlsx workbook built with
openpyxl; service tests run against in-memory fakes, no database involved.
"""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from typing import Any

import openpyxl
import pytest

from auditmind_api.risk.application.file_import import (
    parse_transaction_file,
)
from auditmind_api.risk.application.services import RiskService
from auditmind_api.risk.domain.entities import Transaction
from auditmind_api.shared.errors import ValidationError

CSV_HEADER = "vendor,invoice_no,date,amount,bank_account\n"

GOOD_CSV = (
    CSV_HEADER
    + "Acme Supplies,INV-77821,2026-01-10,5000.00,12-3456\n"
    + "Meridian Logistics,INV-10456,2026-02-09,2321.70,98-7654\n"
)


def _xlsx_bytes(rows: list[list[Any]]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class FakeTransactionRepository:
    def __init__(self) -> None:
        self.transactions: dict[str, Transaction] = {}

    async def bulk_create(self, transactions: list[Transaction]) -> list[Transaction]:
        for t in transactions:
            self.transactions[t.id] = t
        return transactions

    async def list_for_engagement(self, engagement_id: str) -> list[Transaction]:
        return [t for t in self.transactions.values() if t.engagement_id == engagement_id]


class _Stub:
    pass


class FakeAuditTrailRecorder:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, object] | None,
        after_state: dict[str, object] | None,
    ) -> None:
        self.events.append(
            {
                "engagement_id": engagement_id,
                "actor_id": actor_id,
                "action": action,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "before_state": before_state,
                "after_state": after_state,
            }
        )


def _make_service(
    transaction_repo: FakeTransactionRepository, audit: FakeAuditTrailRecorder
) -> RiskService:
    return RiskService(
        transaction_repository=transaction_repo,  # type: ignore[arg-type]
        anomaly_repository=_Stub(),  # type: ignore[arg-type]
        audit_recorder=audit,  # type: ignore[arg-type]
        risk_score_repository=_Stub(),  # type: ignore[arg-type]
        vendor_centrality_source=_Stub(),  # type: ignore[arg-type]
    )


class TestCsvParsing:
    def test_parses_valid_rows(self) -> None:
        parsed = parse_transaction_file(GOOD_CSV.encode(), "ap-export.csv")
        assert parsed.total_rows == 2
        assert parsed.rejected_rows == ()
        assert parsed.source_system == "csv_import"
        first = parsed.records[0]
        assert first["amount"] == Decimal("5000.00")
        assert first["transaction_date"] == date(2026, 1, 10)
        assert first["raw_payload"]["vendor_name"] == "Acme Supplies"
        assert first["raw_payload"]["invoice_number"] == "INV-77821"
        assert first["raw_payload"]["bank_account"] == "12-3456"

    def test_header_aliases_accepted(self) -> None:
        csv_text = (
            "Vendor Name,Invoice Number,Transaction Date,Amount,Bank Account\n"
            "Acme,INV-1,10/01/2026,100.00,12-3456\n"
        )
        parsed = parse_transaction_file(csv_text.encode(), "export.csv")
        assert parsed.total_rows == 1
        assert parsed.records[0]["transaction_date"] == date(2026, 1, 10)

    def test_bad_rows_rejected_with_reasons_not_raised(self) -> None:
        csv_text = (
            CSV_HEADER
            + "Acme Supplies,INV-77821,2026-01-10,5000.00,12-3456\n"
            + "Meridian Logistics,INV-10456,not-a-date,2321.70,98-7654\n"
            + ",INV-10461,2026-02-12,2321.70,98-7654\n"
            + "Acme Supplies,INV-77822,2026-01-11,not-money,12-3456\n"
        )
        parsed = parse_transaction_file(csv_text.encode(), "export.csv")
        assert parsed.total_rows == 4
        assert len(parsed.records) == 1
        assert len(parsed.rejected_rows) == 3
        reasons = {r.row_number: r.reason for r in parsed.rejected_rows}
        assert reasons[3].startswith("Row 3: 'date'")
        assert reasons[4].startswith("Row 4: 'vendor'")
        assert reasons[5].startswith("Row 5: 'amount'")

    def test_missing_required_column_is_a_422(self) -> None:
        csv_text = "vendor,invoice_no,date,amount\nAcme,INV-1,2026-01-10,100.00\n"
        with pytest.raises(ValidationError, match="bank_account"):
            parse_transaction_file(csv_text.encode(), "export.csv")

    def test_unsupported_extension_is_a_422(self) -> None:
        with pytest.raises(ValidationError, match=".csv or .xlsx"):
            parse_transaction_file(b"whatever", "export.xls")

    def test_empty_file_is_a_422(self) -> None:
        with pytest.raises(ValidationError, match="empty"):
            parse_transaction_file(b"", "export.csv")


class TestXlsxParsing:
    def test_parses_a_real_xlsx_workbook(self) -> None:
        content = _xlsx_bytes(
            [
                ["vendor", "invoice_no", "date", "amount", "bank_account"],
                ["Acme Supplies", "INV-77821", "2026-01-10", 5000.00, "12-3456"],
                ["Meridian Logistics", "INV-10456", date(2026, 2, 9), 2321.70, "98-7654"],
            ]
        )
        parsed = parse_transaction_file(content, "ap-export.xlsx")
        assert parsed.total_rows == 2
        assert parsed.rejected_rows == ()
        assert parsed.source_system == "xlsx_import"
        assert parsed.records[0]["amount"] == Decimal("5000.00")
        assert parsed.records[1]["transaction_date"] == date(2026, 2, 9)


class TestServiceImport:
    async def test_imports_valid_rows_and_reports_rejected(
        self,
    ) -> None:
        repo = FakeTransactionRepository()
        audit = FakeAuditTrailRecorder()
        service = _make_service(repo, audit)
        csv_text = (
            CSV_HEADER
            + "Acme Supplies,INV-77821,2026-01-10,5000.00,12-3456\n"
            + "Meridian Logistics,INV-10456,not-a-date,2321.70,98-7654\n"
        )

        result = await service.import_transaction_file(
            engagement_id="eng-1",
            filename="ap-export.csv",
            content=csv_text.encode(),
            created_by="user-1",
        )

        assert result.total_rows == 2
        assert result.imported_count == 1
        assert len(result.rejected_rows) == 1
        assert result.rejected_rows[0].row_number == 3
        assert len(repo.transactions) == 1
        stored = next(iter(repo.transactions.values()))
        assert stored.raw_payload["vendor_name"] == "Acme Supplies"
        assert stored.source_system == "csv_import"
        assert audit.events[-1]["action"] == "risk.transaction_file_imported"
        assert audit.events[-1]["after_state"] == {
            "filename": "ap-export.csv",
            "source_system": "csv_import",
            "total_rows": 2,
            "imported_count": 1,
            "rejected_count": 1,
        }

    async def test_reimport_rejects_duplicates_of_existing_rows(self) -> None:
        repo = FakeTransactionRepository()
        audit = FakeAuditTrailRecorder()
        service = _make_service(repo, audit)

        first = await service.import_transaction_file(
            engagement_id="eng-1",
            filename="ap-export.csv",
            content=GOOD_CSV.encode(),
            created_by="user-1",
        )
        assert first.imported_count == 2

        second = await service.import_transaction_file(
            engagement_id="eng-1",
            filename="ap-export.csv",
            content=GOOD_CSV.encode(),
            created_by="user-1",
        )
        assert second.imported_count == 0
        assert second.total_rows == 2
        assert len(second.rejected_rows) == 2
        assert all("Duplicate of a transaction" in r.reason for r in second.rejected_rows)
        assert len(repo.transactions) == 2  # the population did not double

    async def test_dq_error_rows_are_rejected_not_imported(self) -> None:
        """A row that parses but fails the data-quality check (currency 'US'
        is not a 3-letter code) is rejected with the DQ reason, and the valid
        rows still import."""
        repo = FakeTransactionRepository()
        audit = FakeAuditTrailRecorder()
        service = _make_service(repo, audit)
        csv_text = (
            "vendor,invoice_no,date,amount,bank_account,currency\n"
            + "Acme Supplies,INV-77821,2026-01-10,5000.00,12-3456,US\n"
            + "Meridian Logistics,INV-10456,2026-02-09,2321.70,98-7654,USD\n"
        )

        result = await service.import_transaction_file(
            engagement_id="eng-1",
            filename="ap-export.csv",
            content=csv_text.encode(),
            created_by="user-1",
        )

        assert result.imported_count == 1
        assert len(result.rejected_rows) == 1
        assert result.rejected_rows[0].row_number == 2
        assert "currency" in result.rejected_rows[0].reason

    async def test_empty_data_rows_is_a_422(self) -> None:
        repo = FakeTransactionRepository()
        audit = FakeAuditTrailRecorder()
        service = _make_service(repo, audit)
        with pytest.raises(ValidationError, match="no data rows"):
            await service.import_transaction_file(
                engagement_id="eng-1",
                filename="empty.csv",
                content=CSV_HEADER.encode(),
                created_by="user-1",
            )
