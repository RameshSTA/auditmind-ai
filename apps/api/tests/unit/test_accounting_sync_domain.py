"""Domain tests for the Accounting Sync context (QuickBooks + MYOB):
mappers, trial-balance extraction, the reconciliation proof (including the
unbalanced-trial-balance failure), and the per-provider rate-limit trackers.
Pure functions — no network, no database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from auditmind_api.accounting_sync.domain.entities import (
    Provider,
    ResourceResult,
    SyncResource,
)
from auditmind_api.accounting_sync.domain.rate_limits import (
    MYOB_CALLS_PER_DAY_PER_KEY,
    MYOB_CALLS_PER_SECOND_PER_KEY,
    QB_CALLS_PER_MINUTE_PER_REALM,
    QB_CALLS_PER_SECOND_PER_REALM_APP,
    RateLimitTracker,
    retry_delay_seconds,
)
from auditmind_api.accounting_sync.domain.sync import (
    TrialBalanceTotals,
    build_reconciliation,
    extract_myob_trial_balance_totals,
    extract_quickbooks_trial_balance_totals,
    map_myob_invoice_to_transaction,
    map_quickbooks_invoice_to_transaction,
)


def _ok_results() -> list[ResourceResult]:
    return [
        ResourceResult(
            resource=SyncResource.INVOICES,
            provider_count=2,
            stored_count=2,
            imported_transactions=2,
            skipped_already_imported=0,
        )
    ]


def test_quickbooks_invoice_mapping() -> None:
    record = map_quickbooks_invoice_to_transaction(
        {
            "Id": "123",
            "TotalAmt": "110.00",
            "TxnDate": "2026-11-02",
            "CustomerRef": {"value": "45", "name": "Meridian Supplies"},
            "DocNumber": "INV-10456",
            "TxnStatus": "Payable",
        },
        kind="invoice",
    )
    assert record is not None
    assert record["amount"] == Decimal("110.00")
    assert record["source_system"] == "quickbooks"
    assert record["raw_payload"]["vendor_name"] == "Meridian Supplies"
    assert record["raw_payload"]["quickbooks_id"] == "123"


def test_quickbooks_invoice_without_counterparty_is_skipped_not_guessed() -> None:
    assert (
        map_quickbooks_invoice_to_transaction(
            {"Id": "9", "TotalAmt": "50", "TxnDate": "2026-11-02"},
            kind="invoice",
        )
        is None
    )


def test_myob_bill_mapping_prefers_supplier_invoice_number() -> None:
    record = map_myob_invoice_to_transaction(
        {
            "UID": "abc",
            "Number": "000123",
            "SupplierInvoiceNumber": "SUP-77",
            "TotalAmount": 250.5,
            "Date": "2026-11-02 00:00:00",
            "Supplier": {"Name": "Meridian Supplies"},
            "Status": "Open",
        },
        kind="bill",
    )
    assert record is not None
    assert record["source_system"] == "myob"
    assert record["raw_payload"]["invoice_number"] == "SUP-77"


def test_quickbooks_trial_balance_totals() -> None:
    report = {
        "Rows": {
            "Row": [
                {
                    "ColData": [
                        {"value": "Total"},
                        {"value": "1000.00"},
                        {"value": "1000.00"},
                    ]
                }
            ]
        }
    }
    totals = extract_quickbooks_trial_balance_totals(report)
    assert totals.total_debit == Decimal("1000.00")
    assert totals.total_credit == Decimal("1000.00")
    assert totals.balanced is True


def test_myob_trial_balance_totals_sum_rows() -> None:
    totals = extract_myob_trial_balance_totals(
        [
            {"Debit": "400.00", "Credit": "0"},
            {"Debit": "0", "Credit": "400.00"},
        ]
    )
    assert totals.total_debit == Decimal("400.00")
    assert totals.total_credit == Decimal("400.00")
    assert totals.balanced is True


def test_reconciliation_balanced_when_counts_match_and_trial_balance_balances() -> None:
    proof = build_reconciliation(
        results=_ok_results(),
        trial_balance=TrialBalanceTotals(total_debit=Decimal("10"), total_credit=Decimal("10")),
        is_demo_company=False,
    )
    assert proof.balanced is True
    assert proof.trial_balance_balanced is True


def test_reconciliation_fails_when_trial_balance_is_unbalanced() -> None:
    """An unbalanced trial balance fails the reconciliation proof: the run
    is recorded with balanced=false and the imbalance carried in the proof,
    never hidden behind a green tick."""
    proof = build_reconciliation(
        results=_ok_results(),
        trial_balance=TrialBalanceTotals(
            total_debit=Decimal("1000.00"), total_credit=Decimal("999.00")
        ),
        is_demo_company=False,
    )
    assert proof.balanced is False
    assert proof.trial_balance_balanced is False
    assert proof.trial_balance_total_debit == Decimal("1000.00")
    assert proof.trial_balance_total_credit == Decimal("999.00")


def test_reconciliation_unknown_when_no_trial_balance_totals() -> None:
    proof = build_reconciliation(
        results=_ok_results(),
        trial_balance=TrialBalanceTotals(total_debit=None, total_credit=None),
        is_demo_company=False,
    )
    assert proof.trial_balance_balanced is None
    assert proof.balanced is True  # counts match; balance unknown, not failed


def test_quickbooks_tracker_enforces_per_second_and_per_minute() -> None:
    now = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
    tracker = RateLimitTracker(provider=Provider.QUICKBOOKS)
    for _ in range(QB_CALLS_PER_SECOND_PER_REALM_APP):
        assert tracker.can_call(now)
        tracker.record_call(now)
    assert tracker.can_call(now) is False
    assert tracker.seconds_until_second_reset(now) > 0
    # A minute later the second window has rolled over.
    later = datetime(2026, 12, 3, 10, 1, 0, tzinfo=UTC)
    assert tracker.can_call(later) is True
    # QuickBooks has no daily limit.
    assert tracker.remaining_today(now) is None
    assert QB_CALLS_PER_MINUTE_PER_REALM == 500


def test_myob_tracker_enforces_per_second_and_daily() -> None:
    now = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
    tracker = RateLimitTracker(provider=Provider.MYOB)
    for _ in range(MYOB_CALLS_PER_SECOND_PER_KEY):
        assert tracker.can_call(now)
        tracker.record_call(now)
    assert tracker.can_call(now) is False
    assert tracker.remaining_today(now) == MYOB_CALLS_PER_DAY_PER_KEY - 8


def test_retry_delay_honours_retry_after() -> None:
    assert retry_delay_seconds(attempt=0, retry_after=60) == 60.0
    assert retry_delay_seconds(attempt=0, retry_after=None) == 1.0
    assert retry_delay_seconds(attempt=3, retry_after=None) == 8.0
    # Retry-After is clamped to 1–300 s.
    assert retry_delay_seconds(attempt=0, retry_after=9999) == 300.0
    assert retry_delay_seconds(attempt=0, retry_after=0) == 1.0


def test_rate_limit_constants_are_the_verified_numbers() -> None:
    # Intuit: 500/min/realm, 10/sec/realm+app. MYOB: 8/sec/key, 1M/day/key.
    assert QB_CALLS_PER_MINUTE_PER_REALM == 500
    assert QB_CALLS_PER_SECOND_PER_REALM_APP == 10
    assert MYOB_CALLS_PER_SECOND_PER_KEY == 8
    assert MYOB_CALLS_PER_DAY_PER_KEY == 1_000_000


@pytest.mark.parametrize("provider", [Provider.QUICKBOOKS, Provider.MYOB])
def test_job_backoff_is_exponential_capped_at_60(provider: Provider) -> None:
    from auditmind_api.accounting_sync.domain.rate_limits import (
        job_backoff_delay_minutes,
    )

    assert job_backoff_delay_minutes(0) == 1
    assert job_backoff_delay_minutes(1) == 2
    assert job_backoff_delay_minutes(5) == 32
    assert job_backoff_delay_minutes(9) == 60
