"""Domain tests for the PBC context — pure functions and value objects only:
effective status, completeness math, magic-link tokens, heuristic prescreen,
and the human-review rule. No HTTP, no database."""

from __future__ import annotations

from datetime import date

from auditmind_api.pbc.domain.entities import (
    DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD,
    PbcRequest,
    PrescreenVerdict,
    RequestPriority,
    RequestStatus,
    compute_completeness,
)
from auditmind_api.pbc.domain.magic_link import (
    generate_magic_link_token,
    hash_magic_link_token,
)
from auditmind_api.pbc.domain.prescreen import (
    classify_heuristic,
    needs_human_review,
)


def _request(
    *,
    request_id: str,
    status: RequestStatus = RequestStatus.REQUESTED,
    due_date: date | None = None,
) -> PbcRequest:
    return PbcRequest(
        id=request_id,
        engagement_id="eng-1",
        period_label="FY2026",
        title="Bank statements",
        description="",
        document_type_expected="bank_statement",
        assignee_name="Client",
        assignee_email="client@example.com",
        due_date=due_date,
        status=status,
        priority=RequestPriority.HIGH,
    )


# --- effective status --------------------------------------------------------------


def test_requested_item_becomes_overdue_after_its_due_date() -> None:
    request = _request(request_id="r-1", due_date=date(2026, 12, 1))
    assert request.effective_status(date(2026, 12, 1)) is RequestStatus.REQUESTED
    assert request.effective_status(date(2026, 12, 2)) is RequestStatus.OVERDUE


def test_received_and_waived_items_never_become_overdue() -> None:
    past = date(2026, 11, 1)
    assert (
        _request(request_id="r-1", status=RequestStatus.RECEIVED, due_date=past).effective_status(
            date(2026, 12, 3)
        )
        is RequestStatus.RECEIVED
    )
    assert (
        _request(request_id="r-2", status=RequestStatus.WAIVED, due_date=past).effective_status(
            date(2026, 12, 3)
        )
        is RequestStatus.WAIVED
    )


# --- completeness ---------------------------------------------------------------------


def test_completeness_counts_overdue_inside_outstanding() -> None:
    requests = [
        _request(request_id="r-1", status=RequestStatus.RECEIVED),
        _request(request_id="r-2", status=RequestStatus.WAIVED),
        _request(request_id="r-3", due_date=date(2026, 11, 1)),
        _request(request_id="r-4", due_date=date(2026, 12, 31)),
    ]
    result = compute_completeness(
        engagement_id="eng-1",
        period_label="FY2026",
        requests=requests,
        today=date(2026, 12, 3),
    )
    assert result.total == 4
    assert result.received == 1
    assert result.waived == 1
    assert result.overdue == 1
    assert result.outstanding == 2
    assert result.percent_complete == 50.0


def test_completeness_is_100_percent_with_no_requests() -> None:
    result = compute_completeness(
        engagement_id="eng-1",
        period_label=None,
        requests=[],
        today=date(2026, 12, 3),
    )
    assert result.total == 0
    assert result.percent_complete == 100.0


# --- magic links ------------------------------------------------------------------------


def test_magic_link_token_hash_is_stable_and_never_the_token() -> None:
    token = generate_magic_link_token()
    assert token != hash_magic_link_token(token)
    assert hash_magic_link_token(token) == hash_magic_link_token(token)
    assert hash_magic_link_token(token + "x") != hash_magic_link_token(token)
    assert len(hash_magic_link_token(token)) == 64


# --- heuristic prescreen -------------------------------------------------------------------


def test_prescreen_unreadable_when_no_text_can_be_extracted() -> None:
    result = classify_heuristic(
        filename="scan.pdf",
        text="   ",
        page_count=0,
        document_type_expected="bank_statement",
    )
    assert result.verdict is PrescreenVerdict.UNREADABLE
    assert result.gaps
    assert "no readable text" in result.gaps[0].lower()


def test_prescreen_matches_bank_statement_with_source_snippet() -> None:
    text = (
        "Bank Statement\n"
        "Account: 12345678\n"
        "Period ending 30 June 2026\n"
        "Total amount $12,340.56\n"
    )
    result = classify_heuristic(
        filename="bank-statement-june.pdf",
        text=text,
        page_count=4,
        document_type_expected="bank_statement",
        expected_fields=("period_end", "total_amount"),
    )
    assert result.verdict is PrescreenVerdict.MATCH
    assert result.confidence >= DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD
    assert not result.gaps
    fields = {field.field: field for field in result.extracted_fields}
    assert fields["total_amount"].value == "$12,340.56"
    # The source snippet sits beside the value — the reviewer verifies it
    # in one glance, without opening the file.
    assert "$12,340.56" in fields["total_amount"].source_snippet


def test_prescreen_flags_wrong_document() -> None:
    result = classify_heuristic(
        filename="holiday-photos.pdf",
        text="Beach photos from the trip, nothing financial here.",
        page_count=2,
        document_type_expected="trial_balance",
    )
    assert result.verdict is PrescreenVerdict.WRONG_DOCUMENT
    assert any("trial balance" in gap for gap in result.gaps)


def test_prescreen_flags_missing_pages_and_missing_fields() -> None:
    text = "Trial Balance\nPage 1 of 3\nSome accounts listed here."
    result = classify_heuristic(
        filename="trial-balance.pdf",
        text=text,
        page_count=1,
        document_type_expected="trial_balance",
        expected_fields=("total_amount",),
    )
    assert result.verdict is PrescreenVerdict.INCOMPLETE
    assert any("page 1 of 3" in gap.lower() for gap in result.gaps)
    assert any("total_amount" in gap for gap in result.gaps)


# --- human-review rule ----------------------------------------------------------------------


def test_low_confidence_match_still_needs_human_review() -> None:
    assert needs_human_review(
        verdict=PrescreenVerdict.MATCH,
        confidence=DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD - 0.01,
    )
    assert not needs_human_review(
        verdict=PrescreenVerdict.MATCH,
        confidence=DEFAULT_PRESCREEN_CONFIDENCE_THRESHOLD,
    )
    assert needs_human_review(
        verdict=PrescreenVerdict.INCOMPLETE,
        confidence=0.99,
    )
    assert needs_human_review(
        verdict=PrescreenVerdict.WRONG_DOCUMENT,
        confidence=0.99,
    )
