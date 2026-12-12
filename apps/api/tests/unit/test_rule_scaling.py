"""Split-payment detection must match a simple reference and stay fast on large histories."""

from __future__ import annotations

import random
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from auditmind_api.risk.application.rules import detect_split_payments
from auditmind_api.risk.domain.entities import Transaction

_FLOOR = Decimal("9500")
_THRESHOLD = Decimal("10000")


def _txn(i: int, vendor: str, amount: Decimal, when: date) -> Transaction:
    return Transaction(
        id=f"t{i:06d}",
        engagement_id="e",
        source_system="s",
        amount=amount,
        currency="AUD",
        transaction_date=when,
        raw_payload={"vendor_name": vendor},
        created_by="x",
        created_at=datetime(2025, 1, 1, tzinfo=UTC),
    )


def _reference(txns: list[Transaction], window_days: int) -> set[str]:
    """The original quadratic algorithm, kept here as the specification."""
    out: set[str] = set()
    by_vendor: dict[str, list[Transaction]] = {}
    for t in txns:
        by_vendor.setdefault(str(t.raw_payload["vendor_name"]).casefold(), []).append(t)
    for group in by_vendor.values():
        ordered = sorted(group, key=lambda t: (t.transaction_date, t.id))
        for index, txn in enumerate(ordered):
            if not txn.amount < _FLOOR:
                continue
            window = [
                o
                for o in ordered[: index + 1]
                if 0 <= (txn.transaction_date - o.transaction_date).days <= window_days
                and o.amount < _FLOOR
            ]
            if len(window) < 2:
                continue
            amounts = [t.amount for t in window]
            if max(amounts) <= min(amounts) * Decimal("1.25") and sum(amounts) >= _THRESHOLD:
                out.add(txn.id)
    return out


def test_sliding_window_matches_reference_on_random_data() -> None:
    rng = random.Random(7)
    for window_days in (3, 7, 14):
        txns = [
            _txn(
                i,
                f"Vendor {rng.randint(1, 6)}",
                Decimal(str(round(rng.uniform(1500, 9800), 2))),
                date(2025, 1, 1) + timedelta(days=rng.randint(0, 60)),
            )
            for i in range(600)
        ]
        got = {c.transaction_id for c in detect_split_payments(txns, window_days=window_days)}
        assert got == _reference(txns, window_days), window_days


def test_split_detection_is_fast_for_one_huge_vendor() -> None:
    txns = [
        _txn(i, "Big Vendor", Decimal("100") + i % 50, date(2025, 1, 1) + timedelta(days=i % 365))
        for i in range(20_000)
    ]
    start = time.perf_counter()
    detect_split_payments(txns)
    assert time.perf_counter() - start < 2.0
