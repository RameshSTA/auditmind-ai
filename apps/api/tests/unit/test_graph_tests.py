"""Unit tests for the pre-built knowledge-graph tests (Wave 3, item 3).

The three tests run over vendor records + the employee roster and produce
citable exceptions with the graph path inside — or an honest ``no_data``
verdict when the inputs they need are absent, never a pass on empty input.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from auditmind_api.kg.application.graph_tests import (
    GRAPH_TEST_DEFINITIONS,
    load_employee_roster,
    run_graph_tests,
)
from auditmind_api.kg.application.services import KnowledgeGraphService
from auditmind_api.kg.domain.entities import (
    EmployeeTestRecord,
    VendorEntity,
    VendorTestRecord,
)
from auditmind_api.shared.errors import ValidationError


def _keystone() -> VendorTestRecord:
    return VendorTestRecord(
        vendor_id="v-keystone",
        vendor_name="Keystone Procurement Services",
        bank_account="AU-062-001-48392017",
        created_by="J. Alvarez",
        approved_by="J. Alvarez",
        created_date=date(2025, 12, 30),
        first_payment_date=date(2026, 1, 5),
        first_payment_amount=Decimal("12480.00"),
        first_payment_transaction_id="txn-1170",
        last_payment_date=date(2026, 1, 5),
        payment_count=1,
    )


def _meridian() -> VendorTestRecord:
    return VendorTestRecord(
        vendor_id="v-meridian",
        vendor_name="Meridian Logistics",
        first_payment_date=date(2026, 1, 1),
        first_payment_amount=Decimal("32.73"),
        first_payment_transaction_id="txn-1001",
        last_payment_date=date(2026, 3, 30),
        payment_count=16,
    )


def _roster() -> list[EmployeeTestRecord]:
    return load_employee_roster()


def _by_id(results) -> dict[str, object]:
    return {r.test_id: r for r in results}


def test_all_three_tests_fire_on_keystone() -> None:
    results = run_graph_tests(
        [_keystone(), _meridian()],
        _roster(),
        population_end=date(2026, 3, 31),
        graph_source="neo4j",
    )
    by_id = _by_id(results)

    shared = by_id["vendor_shares_bank_account_with_employee"]
    assert shared.verdict == "exception"
    assert len(shared.exceptions) == 1
    assert shared.exceptions[0].path == (
        "Vendor Keystone Procurement Services → bank account …2017 " "← Employee J. Alvarez"
    )
    assert "48392017" not in shared.exceptions[0].path
    assert shared.graph_source == "neo4j"

    self_approved = by_id["vendor_created_by_own_approver"]
    assert self_approved.verdict == "exception"
    assert self_approved.exceptions[0].path == (
        "Vendor Keystone Procurement Services → created by J. Alvarez → "
        "approved by J. Alvarez (same person)"
    )

    dormant = by_id["new_vendor_large_first_payment_then_dormant"]
    assert dormant.verdict == "exception"
    assert dormant.exceptions[0].path == (
        "Vendor Keystone Procurement Services → first payment $12,480.00 on "
        "2026-01-05 (6 days after creation) → dormant since 2026-01-05"
    )


def test_clean_vendor_produces_no_exceptions() -> None:
    results = run_graph_tests(
        [_meridian()],
        _roster(),
        population_end=date(2026, 3, 31),
        graph_source="neo4j",
    )
    by_id = _by_id(results)
    assert by_id["vendor_shares_bank_account_with_employee"].verdict == "no_data"
    assert by_id["vendor_created_by_own_approver"].verdict == "no_data"
    assert by_id["new_vendor_large_first_payment_then_dormant"].verdict == "no_data"


def test_no_roster_is_no_data_not_a_clearance() -> None:
    results = run_graph_tests(
        [_keystone()], [], population_end=date(2026, 3, 31), graph_source="neo4j"
    )
    by_id = _by_id(results)
    shared = by_id["vendor_shares_bank_account_with_employee"]
    assert shared.verdict == "no_data"
    assert shared.exceptions == ()


def test_small_first_payment_is_not_an_exception() -> None:
    small = VendorTestRecord(
        vendor_id="v-small",
        vendor_name="Small Vendor",
        created_date=date(2026, 1, 1),
        first_payment_date=date(2026, 1, 5),
        first_payment_amount=Decimal("500.00"),
        last_payment_date=date(2026, 1, 5),
        payment_count=1,
    )
    results = run_graph_tests(
        [small], _roster(), population_end=date(2026, 3, 31), graph_source="neo4j"
    )
    by_id = _by_id(results)
    assert by_id["new_vendor_large_first_payment_then_dormant"].verdict == "no_exception"


def test_dormancy_is_not_claimed_when_data_ends_too_soon() -> None:
    recent = VendorTestRecord(
        vendor_id="v-recent",
        vendor_name="Recent Vendor",
        created_date=date(2026, 3, 1),
        first_payment_date=date(2026, 3, 10),
        first_payment_amount=Decimal("15000.00"),
        last_payment_date=date(2026, 3, 10),
        payment_count=1,
    )
    results = run_graph_tests(
        [recent], _roster(), population_end=date(2026, 3, 31), graph_source="neo4j"
    )
    by_id = _by_id(results)
    # Only 21 days of observation after the first payment — dormancy cannot
    # be established, so this is no_exception, not an exception.
    assert by_id["new_vendor_large_first_payment_then_dormant"].verdict == "no_exception"


def test_definitions_list_three_tests() -> None:
    assert [d["test_id"] for d in GRAPH_TEST_DEFINITIONS] == [
        "vendor_shares_bank_account_with_employee",
        "vendor_created_by_own_approver",
        "new_vendor_large_first_payment_then_dormant",
    ]


# --- service-level -----------------------------------------------------------


class FakeGraphStore:
    def __init__(
        self,
        *,
        fail: bool = False,
        vendors: list[VendorEntity] | None = None,
    ) -> None:
        self.fail = fail
        self.vendors = vendors or []

    async def list_vendors(self, *, engagement_id: str) -> list[VendorEntity]:
        if self.fail:
            raise RuntimeError("Neo4j unreachable")
        return self.vendors


class FakeAttributeSource:
    def __init__(self, vendors: list[VendorTestRecord]) -> None:
        self.vendors = vendors

    async def list_vendor_attributes(self, *, engagement_id: str) -> list[VendorTestRecord]:
        return self.vendors


class FakeFindingRecorder:
    def __init__(self) -> None:
        self.created: list[dict[str, str]] = []

    async def create_finding(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        created_by: str,
    ) -> str:
        finding_id = f"finding-{len(self.created) + 1}"
        self.created.append(
            {
                "id": finding_id,
                "engagement_id": engagement_id,
                "title": title,
                "description": description,
                "severity": severity,
                "created_by": created_by,
            }
        )
        return finding_id


class FakeAuditRecorder:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []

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
        self.records.append(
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


def _service(
    *,
    vendors: list[VendorTestRecord] | None = None,
    store_fail: bool = False,
    node_vendors: list[VendorEntity] | None = None,
    recorder: FakeFindingRecorder | None = None,
    audit_recorder: FakeAuditRecorder | None = None,
) -> KnowledgeGraphService:
    return KnowledgeGraphService(
        transaction_source=None,  # type: ignore[arg-type]
        candidate_repository=None,  # type: ignore[arg-type]
        graph_store=FakeGraphStore(fail=store_fail, vendors=node_vendors),  # type: ignore[arg-type]
        vendor_attribute_source=FakeAttributeSource(
            vendors if vendors is not None else [_keystone()]
        ),
        finding_recorder=recorder,
        audit_recorder=audit_recorder,
    )


async def test_service_run_prefers_node_attributes_over_payload_attributes() -> None:
    # The payload says Keystone was created by its own approver (J. Alvarez);
    # the Neo4j Vendor node says it was created by M. Chen and approved by
    # J. Alvarez. The node wins, so test (b) must not fire — while test (a)
    # still fires, because the bank account is matched from the payload, not
    # the node's last four digits.
    node_vendor = VendorEntity(
        id="v-keystone",
        engagement_id="eng-1",
        name="Keystone Procurement Services",
        normalized_name="keystone procurement services",
        transaction_count=1,
        total_amount_by_currency={"USD": Decimal("12480.00")},
        bank_account_last4="2017",
        created_by="M. Chen",
        approved_by="J. Alvarez",
        created_date=date(2025, 12, 30),
    )
    service = _service(node_vendors=[node_vendor])
    results = await service.run_graph_tests(engagement_id="eng-1")
    by_id = _by_id(results)

    assert by_id["vendor_shares_bank_account_with_employee"].verdict == "exception"
    assert by_id["vendor_created_by_own_approver"].verdict == "no_exception"


async def test_service_run_reports_neo4j_source_when_graph_answers() -> None:
    service = _service()
    [first, *_] = await service.run_graph_tests(engagement_id="eng-1")
    assert first.graph_source == "neo4j"
    assert first.verdict == "exception"


async def test_service_run_falls_back_to_postgres_and_labels_it() -> None:
    service = _service(store_fail=True)
    [first, *_] = await service.run_graph_tests(engagement_id="eng-1")
    assert first.graph_source == "postgres-fallback"
    assert first.verdict == "exception"


async def test_service_run_creates_draft_findings_with_graph_path() -> None:
    recorder = FakeFindingRecorder()
    service = _service(recorder=recorder)
    results = await service.run_graph_tests(
        engagement_id="eng-1", create_findings=True, created_by="user-1"
    )
    assert len(recorder.created) == 2
    # Only (a) and (b) fire: the population itself ends on Keystone's first
    # payment (2026-01-05), so dormancy — which needs the data to extend at
    # least 60 days past the first payment — cannot be established.
    for result in results:
        for exception in result.exceptions:
            assert exception.finding_id is not None
    first_finding = recorder.created[0]
    assert "Keystone Procurement Services" in first_finding["title"]
    assert "→ bank account …2017 ← Employee J. Alvarez" in first_finding["description"]
    assert "draft" in first_finding["description"]
    assert first_finding["severity"] == "high"


async def test_service_run_without_recorder_refuses_to_create_findings() -> None:
    service = _service()
    with pytest.raises(ValidationError):
        await service.run_graph_tests(
            engagement_id="eng-1", create_findings=True, created_by="user-1"
        )


async def test_service_run_without_attribute_source_reports_no_data() -> None:
    service = KnowledgeGraphService(
        transaction_source=None,  # type: ignore[arg-type]
        candidate_repository=None,  # type: ignore[arg-type]
        graph_store=FakeGraphStore(),  # type: ignore[arg-type]
    )
    results = await service.run_graph_tests(engagement_id="eng-1")
    assert all(r.verdict == "no_data" for r in results)
    assert "not configured" in results[0].notes


async def test_service_run_records_graph_tests_run_audit_event() -> None:
    audit_recorder = FakeAuditRecorder()
    service = _service(audit_recorder=audit_recorder)
    await service.run_graph_tests(engagement_id="eng-1", created_by="user-1")

    assert len(audit_recorder.records) == 1
    record = audit_recorder.records[0]
    assert record["action"] == "kg.graph_tests_run"
    assert record["subject_type"] == "graph_test_run"
    assert record["actor_id"] == "user-1"
    after_state = record["after_state"]
    assert isinstance(after_state, dict)
    assert after_state["graph_source"] == "neo4j"
    assert after_state["verdicts"] == {
        "vendor_shares_bank_account_with_employee": "exception",
        "vendor_created_by_own_approver": "exception",
        "new_vendor_large_first_payment_then_dormant": "no_exception",
    }
    assert after_state["exception_count"] == 2
    assert after_state["findings_created"] == 0


def test_list_graph_tests_returns_three_definitions() -> None:
    assert len(KnowledgeGraphService.list_graph_tests()) == 3
