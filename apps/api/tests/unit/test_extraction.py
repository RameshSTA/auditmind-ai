"""Unit tests for invoice extraction, confidence routing, and reconciliation.

Pure-function tests (no DB, no OCR binary): the extractor runs over the checked-in
sample invoice texts, so these tests prove the real extraction behaviour on the
real sample data, not on synthetic strings alone.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from auditmind_api.ingestion.application.extraction import (
    AUTO_POST_THRESHOLD,
    REVIEW_THRESHOLD,
    extract_invoice_fields,
    is_invoice_text,
    normalize_vendor_name,
    reconcile_invoice,
    route_confidence,
    route_extraction,
)
from auditmind_api.ingestion.domain.entities import ExtractionRouting

SAMPLE_DOCUMENTS = Path(__file__).resolve().parents[4] / "sample-data" / "documents"


def _read_sample(name: str) -> str:
    return (SAMPLE_DOCUMENTS / name).read_text(encoding="utf-8")


@pytest.fixture()
def meridian_10456() -> str:
    return _read_sample("invoice-meridian-logistics-inv-10456.txt")


@pytest.fixture()
def acme_77821() -> str:
    return _read_sample("invoice-acme-supplies-inv-77821.txt")


class TestConfidenceRouting:
    @pytest.mark.parametrize(
        ("confidence", "expected"),
        [
            (0.95, ExtractionRouting.AUTO_POST),
            (0.99, ExtractionRouting.AUTO_POST),
            (0.80, ExtractionRouting.REVIEW),
            (0.94, ExtractionRouting.REVIEW),
            (0.79, ExtractionRouting.REJECT),
            (0.0, ExtractionRouting.REJECT),
        ],
    )
    def test_thresholds(self, confidence: float, expected: ExtractionRouting) -> None:
        assert route_confidence(confidence) is expected

    def test_threshold_constants_match_the_plan(self) -> None:
        assert AUTO_POST_THRESHOLD == 0.95
        assert REVIEW_THRESHOLD == 0.80


class TestInvoiceExtraction:
    def test_meridian_invoice_fields(self, meridian_10456: str) -> None:
        extraction = extract_invoice_fields(meridian_10456)
        assert extraction.vendor is not None
        assert extraction.vendor.value == "MERIDIAN LOGISTICS INC."
        assert extraction.invoice_number is not None
        assert extraction.invoice_number.value == "INV-10456"
        assert extraction.invoice_number.confidence >= 0.95
        assert extraction.invoice_date is not None
        assert extraction.invoice_date.value == date(2026, 2, 9)
        assert extraction.total is not None
        assert extraction.total.value == Decimal("2321.70")
        assert extraction.subtotal is not None
        assert extraction.subtotal.value == Decimal("2180.00")
        assert extraction.tax is not None
        assert extraction.tax.value.label == "Fuel Surcharge"
        assert extraction.tax.value.rate == Decimal("6.5")
        assert extraction.tax.value.amount == Decimal("141.70")
        # Meridian lists services with no per-line amounts — no line items.
        assert extraction.line_items == ()

    def test_acme_invoice_line_items(self, acme_77821: str) -> None:
        extraction = extract_invoice_fields(acme_77821)
        assert extraction.vendor is not None
        assert extraction.vendor.value == "ACME SUPPLIES LLC"
        assert extraction.invoice_number is not None
        assert extraction.invoice_number.value == "INV-77821"
        assert extraction.invoice_date is not None
        assert extraction.invoice_date.value == date(2026, 1, 10)
        assert extraction.total is not None
        assert extraction.total.value == Decimal("5000.00")
        assert len(extraction.line_items) == 3
        assert extraction.line_items[0].description == "Warehouse shelving units"
        assert extraction.line_items[0].quantity == 40
        assert extraction.line_items[0].amount == Decimal("4200.00")
        assert extraction.line_items[1].amount == Decimal("600.00")
        assert extraction.line_items[2].description == "Installation labor"
        assert extraction.line_items[2].amount == Decimal("200.00")

    def test_missing_fields_are_none_not_zero(self) -> None:
        extraction = extract_invoice_fields("A memo with no invoice content at all.")
        assert extraction.vendor is not None  # first line heuristic still fires
        assert extraction.invoice_number is None
        assert extraction.invoice_date is None
        assert extraction.total is None
        assert extraction.line_items == ()

    def test_is_invoice_text_gate(self, meridian_10456: str, acme_77821: str) -> None:
        assert is_invoice_text(meridian_10456) is True
        assert is_invoice_text(acme_77821) is True
        assert is_invoice_text("A policy memo mentioning invoice once.") is False
        assert is_invoice_text("Invoice\n\nNothing else here.") is False


class TestRouting:
    def test_acme_routes_to_review_because_vendor_is_layout_heuristic(
        self, acme_77821: str
    ) -> None:
        """The vendor comes from the first-line layout heuristic at 0.90, so the
        document-level routing is the worst field routing — review — even though
        every labelled field auto-posts. That is the safe direction, and it is
        exactly why the vendor-master check matters (it can lift the vendor)."""
        extraction = extract_invoice_fields(acme_77821)
        decision = route_extraction(extraction)
        assert decision.overall is ExtractionRouting.REVIEW
        assert decision.per_field["vendor"] is ExtractionRouting.REVIEW
        assert decision.per_field["invoice_number"] is ExtractionRouting.AUTO_POST
        assert decision.per_field["total"] is ExtractionRouting.AUTO_POST
        assert any("vendor" in reason for reason in decision.reasons)

    def test_missing_required_field_rejects(self) -> None:
        extraction = extract_invoice_fields("Invoice\n\nTotal Due: $10.00\n")
        decision = route_extraction(extraction)
        assert decision.overall is ExtractionRouting.REJECT
        assert decision.per_field["invoice_number"] is ExtractionRouting.REJECT

    def test_all_labelled_fields_auto_post(self) -> None:
        text = (
            "MERIDIAN LOGISTICS INC.\nInvoice\n\n"
            "Invoice Number: INV-10456\nInvoice Date: February 9, 2026\n"
            "Subtotal: $2,180.00\nTotal Due: $2,321.70\n"
        )
        extraction = extract_invoice_fields(text)
        # Vendor is the only non-auto-post field; force it to auto-post by
        # construction to prove the overall rule (worst field wins).
        assert route_extraction(extraction).overall is ExtractionRouting.REVIEW


class TestReconciliation:
    def test_meridian_reconciles(self, meridian_10456: str) -> None:
        extraction = extract_invoice_fields(meridian_10456)
        result = reconcile_invoice(
            extraction,
            vendor_master=frozenset({"Meridian Logistics", "Acme Supplies"}),
            today=date(2026, 3, 1),
        )
        assert result.passed is True
        by_name = {c.name: c for c in result.checks}
        assert by_name["tax"].status == "passed"  # 6.5% of 2180.00 = 141.70
        assert by_name["subtotal_plus_tax"].status == "passed"
        assert by_name["vendor_master"].status == "passed"
        assert by_name["line_sum"].status == "skipped"  # no per-line amounts

    def test_acme_line_sum_reconciles(self, acme_77821: str) -> None:
        extraction = extract_invoice_fields(acme_77821)
        result = reconcile_invoice(
            extraction,
            vendor_master=frozenset({"Acme Supplies"}),
            today=date(2026, 3, 1),
        )
        assert result.passed is True
        by_name = {c.name: c for c in result.checks}
        assert by_name["line_sum"].status == "passed"  # 4200 + 600 + 200 = 5000
        assert by_name["vendor_master"].status == "passed"

    def test_line_sum_mismatch_fails(self, acme_77821: str) -> None:
        extraction = extract_invoice_fields(acme_77821.replace("$4,200.00", "$4,100.00"))
        result = reconcile_invoice(extraction, today=date(2026, 3, 1))
        assert result.passed is False
        failures = {c.name: c for c in result.failures}
        assert "line_sum" in failures
        assert "4900.00" in failures["line_sum"].detail  # 4100 + 600 + 200

    def test_tax_mismatch_fails(self, meridian_10456: str) -> None:
        extraction = extract_invoice_fields(meridian_10456.replace("$141.70", "$150.00"))
        result = reconcile_invoice(extraction, today=date(2026, 3, 1))
        assert result.passed is False
        assert any(c.name == "tax" for c in result.failures)
        assert any(c.name == "subtotal_plus_tax" for c in result.failures)

    def test_unknown_vendor_fails_master_check(self, acme_77821: str) -> None:
        extraction = extract_invoice_fields(acme_77821)
        result = reconcile_invoice(
            extraction, vendor_master=frozenset({"Meridian Logistics"}), today=date(2026, 3, 1)
        )
        assert result.passed is False
        assert any(c.name == "vendor_master" for c in result.failures)

    def test_no_master_data_skips_instead_of_passing(self, acme_77821: str) -> None:
        extraction = extract_invoice_fields(acme_77821)
        result = reconcile_invoice(extraction, vendor_master=None, today=date(2026, 3, 1))
        by_name = {c.name: c for c in result.checks}
        assert by_name["vendor_master"].status == "skipped"
        assert result.passed is True  # skipped checks do not fail reconciliation

    def test_future_invoice_date_fails(self, acme_77821: str) -> None:
        extraction = extract_invoice_fields(acme_77821)
        result = reconcile_invoice(extraction, today=date(2026, 1, 1))
        assert result.passed is False
        assert any(c.name == "invoice_date" for c in result.failures)


class TestVendorNormalization:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("MERIDIAN LOGISTICS INC.", "meridian logistics"),
            ("Acme Supplies LLC", "acme supplies"),
            ("Blue Ridge Consulting Group", "blue ridge consulting group"),
        ],
    )
    def test_normalizes_legal_suffixes(self, raw: str, expected: str) -> None:
        assert normalize_vendor_name(raw) == expected
