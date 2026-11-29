"""Unit tests for the transaction data-quality checks (``risk/application/data_quality.py``).

Pure-function tests: no database, no service, no I/O — the checks run over plain record
dicts, exactly as ``RiskService.import_transactions`` hands them over.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from auditmind_api.risk.application.data_quality import check_transaction_records


def valid_record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "amount": Decimal("500.00"),
        "currency": "USD",
        "source_system": "manual_import",
        "transaction_date": date(2026, 1, 1),
        "raw_payload": {"vendor_name": "Acme", "invoice": "INV-1"},
    }
    record.update(overrides)
    return record


def test_clean_batch_is_valid_with_no_issues() -> None:
    report = check_transaction_records(
        [valid_record(), valid_record(amount=Decimal("700.00"))], today=date(2026, 11, 29)
    )

    assert report.is_valid
    assert report.errors == ()
    assert report.warnings == ()
    assert report.total_records == 2
    assert "0 error(s), 0 warning(s)" in report.summary()


def test_missing_required_fields_are_errors_with_record_index() -> None:
    report = check_transaction_records([{"currency": "USD"}], today=date(2026, 11, 29))

    assert not report.is_valid
    codes = {(i.field, i.code) for i in report.errors}
    assert ("amount", "missing_field") in codes
    assert ("source_system", "missing_field") in codes
    assert ("transaction_date", "missing_field") in codes
    assert ("raw_payload", "missing_field") in codes
    assert report.invalid_record_indices == (0,)
    assert all(i.record_index == 0 for i in report.errors)


def test_wrong_types_are_errors_not_crashes() -> None:
    report = check_transaction_records(
        [
            valid_record(
                amount="500.00",  # strings are the interface layer's job to parse
                transaction_date="2026-01-01",
                raw_payload=["not", "a", "mapping"],
            )
        ],
        today=date(2026, 11, 29),
    )

    assert not report.is_valid
    assert {(i.field, i.code) for i in report.errors} == {
        ("amount", "invalid_type"),
        ("transaction_date", "invalid_type"),
        ("raw_payload", "invalid_type"),
    }


def test_non_finite_amounts_are_errors() -> None:
    for bad_amount in (Decimal("NaN"), Decimal("Infinity")):
        report = check_transaction_records(
            [valid_record(amount=bad_amount)], today=date(2026, 11, 29)
        )
        assert not report.is_valid
        assert any(i.code == "invalid_amount" for i in report.errors)


def test_malformed_currency_codes_are_errors() -> None:
    for bad_currency in ("usd", "US", "USDD", "U5D", "US$"):
        report = check_transaction_records(
            [valid_record(currency=bad_currency)], today=date(2026, 11, 29)
        )
        assert not report.is_valid, bad_currency
        assert any(i.code == "invalid_currency" for i in report.errors)


def test_empty_batch_is_an_error() -> None:
    report = check_transaction_records([], today=date(2026, 11, 29))

    assert not report.is_valid
    assert report.total_records == 0
    assert any(i.code == "empty_batch" for i in report.errors)


def test_duplicate_records_in_a_batch_are_warnings_not_errors() -> None:
    """A duplicate payment must still import — it is the duplicate-payment rule's job to
    flag it, and blocking it here would hide the fraud signal."""
    report = check_transaction_records([valid_record(), valid_record()], today=date(2026, 11, 29))

    assert report.is_valid  # warnings alone never block an import
    assert len(report.warnings) == 1
    assert report.warnings[0].code == "duplicate_record"
    assert report.warnings[0].record_index == 1


def test_same_amount_and_vendor_on_different_dates_is_not_a_duplicate() -> None:
    report = check_transaction_records(
        [
            valid_record(transaction_date=date(2026, 1, 1)),
            valid_record(transaction_date=date(2026, 1, 2)),
        ],
        today=date(2026, 11, 29),
    )

    assert report.warnings == ()


def test_non_positive_amounts_and_future_dates_are_warnings() -> None:
    report = check_transaction_records(
        [
            valid_record(amount=Decimal("0")),
            valid_record(amount=Decimal("-10.00")),
            valid_record(transaction_date=date(2027, 1, 1)),
        ],
        today=date(2026, 11, 29),
    )

    assert report.is_valid
    assert {i.code for i in report.warnings} == {"non_positive_amount", "future_date"}
    assert len([i for i in report.warnings if i.code == "non_positive_amount"]) == 2


def test_float_amount_warns_about_precision_loss_but_still_valid() -> None:
    report = check_transaction_records([valid_record(amount=500.10)], today=date(2026, 11, 29))

    assert report.is_valid
    assert [i.code for i in report.warnings] == ["float_amount"]


def test_missing_vendor_name_warns_because_vendor_checks_skip_the_record() -> None:
    report = check_transaction_records(
        [valid_record(raw_payload={"invoice": "INV-9"})], today=date(2026, 11, 29)
    )

    assert report.is_valid
    assert any(i.code == "missing_vendor_name" for i in report.warnings)


def test_issues_for_record_scopes_to_one_record() -> None:
    report = check_transaction_records(
        [valid_record(), {"currency": "USD"}], today=date(2026, 11, 29)
    )

    assert len(report.issues_for_record(0)) == 0
    assert len(report.issues_for_record(1)) == 4
    assert report.issues_for_record(1)[0].record_index == 1
