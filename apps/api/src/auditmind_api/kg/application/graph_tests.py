"""Pre-built knowledge-graph tests — three citable checks over the engagement's
vendor graph, each producing exceptions an auditor can cite in a finding.

The tests are pure functions over vendor records (built from the engagement's
transactions) and the employee roster — no Neo4j, no SQL — so they run
identically whether the graph itself was read from Neo4j or from the Postgres
fallback; the *run* records which source the vendor identities came from
(``graph_source``), honestly labelled either way.

The three tests:

* **(a) ``vendor_shares_bank_account_with_employee``** — a vendor paid into a
  bank account also held by an employee. Path shown in the finding:
  ``Vendor X → bank account …2017 ← Employee Y``.
* **(b) ``vendor_created_by_own_approver``** — the person who created the
  vendor is also the person who approved it. Path: ``Vendor X → created by P
  → approved by P (same person)``.
* **(c) ``new_vendor_large_first_payment_then_dormant``** — a vendor created
  within 30 days before its first payment, whose first payment is >= $10,000,
  with no payment in the 30 days after that first payment — and the data must
  extend at least 60 days past the first payment, so "dormant" means "no
  further payment in the observed window", not "the data ended".

Each test returns one of three verdicts: ``exception`` (at least one citable
exception), ``no_exception`` (the data was sufficient and nothing matched), or
``no_data`` (the inputs the test needs are absent — no bank accounts, no
creator/approver fields, no roster — so the test cannot run, and the result
says so instead of reporting a clearance). A verdict is never a pass/fail on
empty input.

Only the last four characters of a bank account ever appear in a path or an
exception — a full account number is PII that does not belong in a finding.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import TypedDict

from auditmind_api.kg.domain.entities import (
    EmployeeTestRecord,
    GraphTestException,
    GraphTestResult,
    VendorTestRecord,
)

DEFAULT_ROSTER_PATH = Path(__file__).resolve().parents[6] / "sample-data" / "employee-roster.json"

#: A "large" first payment — the same $10,000 Tier 2 threshold the rule engine
#: uses, so the graph test and the rules agree on what "large" means.
_LARGE_FIRST_PAYMENT = Decimal("10000")
#: A vendor is "new" when created within this many days before its first payment.
_NEW_VENDOR_DAYS = 30
#: Dormancy: no payment in this many days after the first payment.
_DORMANT_DAYS = 30
#: The data must extend at least this far past the first payment for dormancy
#: to be observable rather than an artefact of the data ending.
_MIN_OBSERVATION_DAYS = 60


class GraphTestDefinition(TypedDict):
    """One row of the test catalogue — the three fields a ``GraphTestResult``
    takes from its definition, so ``**definition`` type-checks."""

    test_id: str
    name: str
    description: str


GRAPH_TEST_DEFINITIONS: tuple[GraphTestDefinition, ...] = (
    {
        "test_id": "vendor_shares_bank_account_with_employee",
        "name": "Vendor shares bank account with employee",
        "description": (
            "A vendor paid into a bank account also held by an employee — the "
            "shell-vendor / diverted-payment pattern. Needs vendor bank accounts "
            "and an employee roster."
        ),
    },
    {
        "test_id": "vendor_created_by_own_approver",
        "name": "Vendor created by its own approver",
        "description": (
            "The person who created the vendor is also the person who approved "
            "it — self-approval of a new payee. Needs vendor created_by and "
            "approved_by fields."
        ),
    },
    {
        "test_id": "new_vendor_large_first_payment_then_dormant",
        "name": "New vendor, large first payment, then dormant",
        "description": (
            "A vendor created within 30 days before its first payment, whose "
            "first payment is at least $10,000, with no payment in the 30 days "
            "after — and the data must extend 60 days past the first payment so "
            "dormancy is observable. Needs vendor creation dates."
        ),
    },
)


def load_employee_roster(path: Path = DEFAULT_ROSTER_PATH) -> list[EmployeeTestRecord]:
    """Loads the demo employee roster (``sample-data/employee-roster.json``);
    empty when the file is absent or malformed. A real engagement supplies its
    own roster with the run request — this default is demo data only."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    rows = raw.get("employees") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    roster: list[EmployeeTestRecord] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        account = row.get("bank_account")
        if isinstance(name, str) and isinstance(account, str) and name and account:
            roster.append(EmployeeTestRecord(name=name, bank_account=account))
    return roster


def _last4(account: str) -> str:
    return account[-4:] if len(account) >= 4 else "****"


def test_shared_bank_account(
    vendors: list[VendorTestRecord], employees: list[EmployeeTestRecord]
) -> GraphTestResult:
    """Test (a): vendor bank account held by an employee."""
    definition = GRAPH_TEST_DEFINITIONS[0]
    with_account = [v for v in vendors if v.bank_account]
    if not with_account:
        return GraphTestResult(
            **definition,
            verdict="no_data",
            evaluated_vendor_count=len(vendors),
            notes="No vendor in this engagement carries a bank account, so the test cannot run.",
        )
    if not employees:
        return GraphTestResult(
            **definition,
            verdict="no_data",
            evaluated_vendor_count=len(vendors),
            notes="No employee roster was supplied, so the test cannot run.",
        )
    by_account: dict[str, list[EmployeeTestRecord]] = {}
    for employee in employees:
        account = employee.bank_account.strip().casefold()
        if account:
            by_account.setdefault(account, []).append(employee)
    exceptions: list[GraphTestException] = []
    for vendor in with_account:
        assert vendor.bank_account is not None
        account = vendor.bank_account.strip().casefold()
        for employee in by_account.get(account, []):
            exceptions.append(
                GraphTestException(
                    test_id=definition["test_id"],
                    vendor_id=vendor.vendor_id,
                    vendor_name=vendor.vendor_name,
                    path=(
                        f"Vendor {vendor.vendor_name} → bank account "
                        f"…{_last4(vendor.bank_account)} ← Employee {employee.name}"
                    ),
                    severity="high",
                    evidence={
                        "bank_account_last4": _last4(vendor.bank_account),
                        "employee_name": employee.name,
                        "first_payment_transaction_id": vendor.first_payment_transaction_id,
                    },
                )
            )
    return GraphTestResult(
        **definition,
        verdict="exception" if exceptions else "no_exception",
        exceptions=tuple(exceptions),
        evaluated_vendor_count=len(vendors),
        notes=(
            f"{len(exceptions)} exception(s) across {len(with_account)} vendor(s) "
            "with a bank account."
            if exceptions
            else "No vendor shares a bank account with an employee."
        ),
    )


def test_self_approved_vendor(vendors: list[VendorTestRecord]) -> GraphTestResult:
    """Test (b): vendor created by its own approver."""
    definition = GRAPH_TEST_DEFINITIONS[1]
    with_people = [v for v in vendors if v.created_by and v.approved_by]
    if not with_people:
        return GraphTestResult(
            **definition,
            verdict="no_data",
            evaluated_vendor_count=len(vendors),
            notes="No vendor carries created_by / approved_by fields, so the test cannot run.",
        )
    exceptions: list[GraphTestException] = []
    for vendor in with_people:
        assert vendor.created_by is not None and vendor.approved_by is not None
        if vendor.created_by.strip().casefold() == vendor.approved_by.strip().casefold():
            exceptions.append(
                GraphTestException(
                    test_id=definition["test_id"],
                    vendor_id=vendor.vendor_id,
                    vendor_name=vendor.vendor_name,
                    path=(
                        f"Vendor {vendor.vendor_name} → created by "
                        f"{vendor.created_by} → approved by {vendor.approved_by} "
                        "(same person)"
                    ),
                    severity="high",
                    evidence={
                        "created_by": vendor.created_by,
                        "approved_by": vendor.approved_by,
                        "first_payment_transaction_id": vendor.first_payment_transaction_id,
                    },
                )
            )
    return GraphTestResult(
        **definition,
        verdict="exception" if exceptions else "no_exception",
        exceptions=tuple(exceptions),
        evaluated_vendor_count=len(vendors),
        notes=(
            f"{len(exceptions)} exception(s) across {len(with_people)} vendor(s) "
            "with creator/approver data."
            if exceptions
            else "No vendor was created by its own approver."
        ),
    )


def test_new_vendor_large_first_payment_dormant(
    vendors: list[VendorTestRecord], *, population_end: date | None
) -> GraphTestResult:
    """Test (c): new vendor + large first payment, then dormant."""
    definition = GRAPH_TEST_DEFINITIONS[2]
    with_dates = [
        v
        for v in vendors
        if v.created_date is not None
        and v.first_payment_date is not None
        and v.first_payment_amount is not None
    ]
    if not with_dates:
        return GraphTestResult(
            **definition,
            verdict="no_data",
            evaluated_vendor_count=len(vendors),
            notes="No vendor carries a creation date, so the test cannot run.",
        )
    exceptions: list[GraphTestException] = []
    for vendor in with_dates:
        assert vendor.created_date is not None
        assert vendor.first_payment_date is not None
        assert vendor.first_payment_amount is not None
        age_days = (vendor.first_payment_date - vendor.created_date).days
        if age_days < 0 or age_days > _NEW_VENDOR_DAYS:
            continue
        if vendor.first_payment_amount < _LARGE_FIRST_PAYMENT:
            continue
        if vendor.payment_count > 1:
            last = vendor.last_payment_date
            if last is None or (last - vendor.first_payment_date).days > _DORMANT_DAYS:
                continue
        if population_end is not None:
            observed = (population_end - vendor.first_payment_date).days
            if observed < _MIN_OBSERVATION_DAYS:
                continue
        exceptions.append(
            GraphTestException(
                test_id=definition["test_id"],
                vendor_id=vendor.vendor_id,
                vendor_name=vendor.vendor_name,
                path=(
                    f"Vendor {vendor.vendor_name} → first payment "
                    f"${vendor.first_payment_amount:,.2f} on "
                    f"{vendor.first_payment_date.isoformat()} "
                    f"({age_days} days after creation) → dormant since "
                    f"{(vendor.last_payment_date or vendor.first_payment_date).isoformat()}"
                ),
                severity="medium",
                evidence={
                    "vendor_created_date": vendor.created_date.isoformat(),
                    "first_payment_date": vendor.first_payment_date.isoformat(),
                    "first_payment_amount": str(vendor.first_payment_amount),
                    "first_payment_transaction_id": vendor.first_payment_transaction_id,
                    "payment_count": vendor.payment_count,
                },
            )
        )
    return GraphTestResult(
        **definition,
        verdict="exception" if exceptions else "no_exception",
        exceptions=tuple(exceptions),
        evaluated_vendor_count=len(vendors),
        notes=(
            f"{len(exceptions)} exception(s) across {len(with_dates)} vendor(s) "
            "with creation dates."
            if exceptions
            else "No new vendor took a large first payment and then went dormant."
        ),
    )


def run_graph_tests(
    vendors: list[VendorTestRecord],
    employees: list[EmployeeTestRecord],
    *,
    population_end: date | None,
    graph_source: str,
) -> tuple[GraphTestResult, ...]:
    """Runs all three tests and stamps each result with the graph source the
    vendor identities came from (``neo4j`` or ``postgres-fallback``)."""
    results = (
        test_shared_bank_account(vendors, employees),
        test_self_approved_vendor(vendors),
        test_new_vendor_large_first_payment_dormant(vendors, population_end=population_end),
    )
    return tuple(
        GraphTestResult(
            test_id=r.test_id,
            name=r.name,
            description=r.description,
            verdict=r.verdict,
            exceptions=r.exceptions,
            evaluated_vendor_count=r.evaluated_vendor_count,
            graph_source=graph_source,
            notes=r.notes,
        )
        for r in results
    )
