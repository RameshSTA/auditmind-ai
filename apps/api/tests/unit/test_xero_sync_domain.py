"""Domain tests for the Xero Sync context — rate limits, monitoring math,
sync mapping, reconciliation, PKCE, and webhook verification. Pure functions
and value objects only; no HTTP, no database."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from auditmind_api.xero_sync.application.services import code_challenge, generate_code_verifier
from auditmind_api.xero_sync.domain.entities import ResourceResult, SyncResource, XeroTier
from auditmind_api.xero_sync.domain.monitoring import (
    ACFE_MEDIAN_MONTHLY_LOSS_USD,
    COST_OF_WAITING_LABEL,
    DIGEST_MAX_ITEMS,
    cost_of_waiting_for_transaction,
    cost_of_waiting_usd,
    dedupe_key,
    digest_overflow,
    months_between,
    rank_queue,
)
from auditmind_api.xero_sync.domain.rate_limits import (
    CALLS_PER_MINUTE_PER_ORG,
    DAILY_CALLS_HIGHER_PLANS,
    DAILY_CALLS_STARTER,
    RateLimitTracker,
    daily_limit_for_tier,
    job_backoff_delay_minutes,
    retry_delay_seconds,
)
from auditmind_api.xero_sync.domain.sync import (
    SCOPES,
    SYNC_ORDER,
    build_reconciliation,
    extract_trial_balance_totals,
    map_bank_transaction_to_transaction,
    map_invoice_to_transaction,
    parse_xero_date,
    parse_xero_datetime,
    resource_path,
)
from auditmind_api.xero_sync.domain.webhook import verify_webhook_signature

# --- rate limits --------------------------------------------------------------


def test_daily_limit_is_conservative_for_unknown_tier() -> None:
    assert daily_limit_for_tier(XeroTier.UNKNOWN) == DAILY_CALLS_STARTER == 1_000
    assert daily_limit_for_tier(XeroTier.STARTER) == 1_000
    assert daily_limit_for_tier(XeroTier.STANDARD) == DAILY_CALLS_HIGHER_PLANS == 5_000
    assert daily_limit_for_tier(XeroTier.PREMIUM) == 5_000


def test_rate_limit_tracker_enforces_minute_and_daily_budgets() -> None:
    now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    tracker = RateLimitTracker()
    for _ in range(CALLS_PER_MINUTE_PER_ORG):
        assert tracker.can_call(now, XeroTier.STARTER)
        tracker.record_call(now)
    assert not tracker.can_call(now, XeroTier.STARTER)
    assert tracker.seconds_until_minute_reset(now) == pytest.approx(60.0)
    # Next minute window re-opens the minute budget.
    assert tracker.can_call(now + timedelta(minutes=1), XeroTier.STARTER)


def test_rate_limit_tracker_rolls_the_day() -> None:
    day_one = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    tracker = RateLimitTracker(daily_calls_used=999, daily_calls_date=day_one.date())
    assert tracker.remaining_today(day_one, XeroTier.STARTER) == 1
    assert tracker.can_call(day_one, XeroTier.STARTER)
    tracker.record_call(day_one)
    assert not tracker.can_call(day_one, XeroTier.STARTER)  # daily budget spent
    # A new day resets the daily count.
    day_two = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    assert tracker.remaining_today(day_two, XeroTier.STARTER) == 1_000
    assert tracker.can_call(day_two, XeroTier.STARTER)


def test_rate_limit_tracker_reconciles_from_day_limit_remaining_header() -> None:
    now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    tracker = RateLimitTracker(daily_calls_used=10, daily_calls_date=now.date())
    tracker.apply_day_limit_remaining(now, tier=XeroTier.STARTER, day_limit_remaining=950)
    assert tracker.daily_calls_used == 50  # Xero's count wins over the local one
    assert tracker.remaining_today(now, XeroTier.STARTER) == 950


def test_retry_delay_honours_retry_after_and_backs_off() -> None:
    assert retry_delay_seconds(attempt=0, retry_after=120) == 120.0
    assert retry_delay_seconds(attempt=0, retry_after=999) == 300.0  # clamped
    assert retry_delay_seconds(attempt=0, retry_after=None) == 1.0
    assert retry_delay_seconds(attempt=3, retry_after=None) == 8.0
    assert retry_delay_seconds(attempt=10, retry_after=None) == 60.0  # capped


def test_job_backoff_is_exponential_and_capped() -> None:
    assert job_backoff_delay_minutes(0) == 1
    assert job_backoff_delay_minutes(1) == 2
    assert job_backoff_delay_minutes(5) == 32
    assert job_backoff_delay_minutes(10) == 60


# --- monitoring -----------------------------------------------------------------


def test_months_between_counts_whole_calendar_months() -> None:
    assert months_between(date(2026, 1, 15), date(2026, 1, 20)) == 0
    assert months_between(date(2026, 1, 15), date(2026, 3, 14)) == 1
    assert months_between(date(2026, 1, 15), date(2026, 3, 15)) == 2
    assert months_between(date(2026, 3, 15), date(2026, 1, 15)) == 0


def test_cost_of_waiting_is_acfe_benchmark_not_prediction() -> None:
    assert cost_of_waiting_usd(months_undetected=12) == Decimal("118800")
    assert cost_of_waiting_usd(months_undetected=0) == ACFE_MEDIAN_MONTHLY_LOSS_USD
    figure = cost_of_waiting_for_transaction(
        transaction_date=date(2026, 1, 10),
        detected_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
    )
    assert figure["months_undetected"] == 10
    assert figure["cost_of_waiting_usd"] == "99000"
    assert "not a prediction" in str(figure["basis"])
    assert "ACFE 2024 benchmark" in COST_OF_WAITING_LABEL


def test_queue_ranks_severity_first_then_oldest_first() -> None:
    items = [
        {"severity": "low", "detected_at": "2026-12-01T00:00:00", "id": "low-old"},
        {"severity": "critical", "detected_at": "2026-12-03T00:00:00", "id": "crit-new"},
        {"severity": "high", "detected_at": "2026-12-02T00:00:00", "id": "high-mid"},
        {"severity": "critical", "detected_at": "2026-12-01T00:00:00", "id": "crit-old"},
        {"severity": "unknown", "detected_at": "2026-12-01T00:00:00", "id": "unknown"},
    ]
    ranked = rank_queue(items)
    assert [i["id"] for i in ranked] == [
        "crit-old",
        "crit-new",
        "high-mid",
        "low-old",
        "unknown",
    ]


def test_digest_overflow_counts_what_is_not_shown() -> None:
    assert digest_overflow(total_open=40, shown=DIGEST_MAX_ITEMS) == 15
    assert digest_overflow(total_open=3, shown=3) == 0
    assert dedupe_key(anomaly_type="duplicate_payment", transaction_id="txn-1") == (
        "duplicate_payment:txn-1"
    )
    assert dedupe_key(anomaly_type="benford_deviation", transaction_id=None) == (
        "benford_deviation:population"
    )


# --- sync mapping ---------------------------------------------------------------


def test_parse_xero_date_handles_both_forms() -> None:
    assert parse_xero_date("/Date(1704067200000)/") == date(2024, 1, 1)
    assert parse_xero_date("2026-11-30") == date(2026, 11, 30)
    assert parse_xero_date("not a date") is None
    assert parse_xero_date(None) is None


def test_parse_xero_datetime_is_the_watermark() -> None:
    parsed = parse_xero_datetime("/Date(1704067200000)/")
    assert parsed == datetime(2024, 1, 1, tzinfo=UTC)
    assert parse_xero_datetime("2026-11-30T10:00:00") == datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def test_invoice_mapping_skips_rather_than_guesses() -> None:
    good = {
        "InvoiceID": "inv-1",
        "InvoiceNumber": "INV-10456",
        "Type": "ACCPAY",
        "Status": "PAID",
        "Date": "/Date(1761177600000)/",
        "Total": "2321.70",
        "CurrencyCode": "AUD",
        "Contact": {"Name": "Meridian Supplies"},
    }
    record = map_invoice_to_transaction(good)
    assert record is not None
    assert record["amount"] == Decimal("2321.70")
    assert record["currency"] == "AUD"
    assert record["source_system"] == "xero"
    assert record["raw_payload"]["xero_invoice_id"] == "inv-1"
    assert record["raw_payload"]["vendor_name"] == "Meridian Supplies"

    assert map_invoice_to_transaction({**good, "Total": None}) is None
    assert map_invoice_to_transaction({**good, "Date": "garbage"}) is None
    assert map_invoice_to_transaction({**good, "Contact": {}}) is None


def test_bank_transaction_mapping_prefers_contact_then_account() -> None:
    record = map_bank_transaction_to_transaction(
        {
            "BankTransactionID": "bt-1",
            "Type": "SPEND",
            "Status": "RECONCILED",
            "Date": "2026-11-15",
            "Total": "500.00",
            "CurrencyCode": "AUD",
            "Contact": {"Name": "Officeworks"},
            "BankAccount": {"Name": "Business Account"},
        }
    )
    assert record is not None
    assert record["raw_payload"]["xero_bank_transaction_id"] == "bt-1"
    assert record["raw_payload"]["vendor_name"] == "Officeworks"

    no_contact = map_bank_transaction_to_transaction(
        {
            "BankTransactionID": "bt-2",
            "Date": "2026-11-15",
            "Amount": "75.00",
            "Contact": {},
            "BankAccount": {"Name": "Business Account"},
        }
    )
    assert no_contact is not None
    assert no_contact["raw_payload"]["vendor_name"] == "Business Account"
    assert map_bank_transaction_to_transaction({"Date": "2026-11-15"}) is None


def test_trial_balance_totals_and_reconciliation_proof() -> None:
    def row(kind: str, label: str, debit: str, credit: str) -> dict[str, object]:
        return {
            "RowType": kind,
            "Cells": [
                {"Value": label},
                {"Value": debit},
                {"Value": credit},
            ],
        }

    report = {
        "Rows": [
            row("Header", "Account", "Debit", "Credit"),
            row("Row", "Cash", "1000.00", "0.00"),
            row("Row", "Revenue", "0.00", "1000.00"),
            row("Total", "Total", "1000.00", "1000.00"),
        ]
    }
    totals = extract_trial_balance_totals(report)
    assert totals.total_debit == Decimal("1000.00")
    assert totals.total_credit == Decimal("1000.00")
    assert totals.balanced is True

    proof = build_reconciliation(
        results=[
            ResourceResult(
                resource=SyncResource.INVOICES,
                xero_count=5,
                stored_count=5,
                imported_transactions=2,
                skipped_already_imported=3,
            )
        ],
        trial_balance=totals,
        is_demo_company=False,
    )
    assert proof.balanced is True

    unbalanced = build_reconciliation(
        results=[
            ResourceResult(
                resource=SyncResource.INVOICES,
                xero_count=5,
                stored_count=4,  # a row went missing — the proof must say so
                imported_transactions=2,
                skipped_already_imported=2,
            )
        ],
        trial_balance=totals,
        is_demo_company=False,
    )
    assert unbalanced.balanced is False


def test_sync_resources_never_include_journals() -> None:
    paths = [resource_path(resource) for resource in SYNC_ORDER]
    assert not any("Journal" in path for path in paths)
    assert "/Reports/TrialBalance" in paths
    assert "accounting.transactions.read" in SCOPES
    assert not any("write" in scope for scope in SCOPES)


# --- PKCE + webhook -------------------------------------------------------------


def test_pkce_verifier_and_challenge() -> None:
    verifier = generate_code_verifier()
    assert 43 <= len(verifier) <= 128
    import base64

    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    assert code_challenge(verifier) == expected


def test_webhook_signature_verification() -> None:
    secret = "webhook-key"
    payload = b'{"events": [{"tenantId": "tenant-1"}]}'
    digest = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
    import base64

    assert verify_webhook_signature(
        secret=secret,
        payload=payload,
        signature=base64.b64encode(digest).decode(),
    )
    assert verify_webhook_signature(secret=secret, payload=payload, signature=digest.hex())
    assert not verify_webhook_signature(secret=secret, payload=payload, signature="not-a-signature")
    assert not verify_webhook_signature(
        secret="wrong-key",
        payload=payload,
        signature=base64.b64encode(digest).decode(),
    )
