"""Request bodies for the Trust Pack routes — plain Pydantic models, so a
malformed body fails validation before the service ever sees it."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class UpdateControlBody(BaseModel):
    status: str = Field(
        ...,
        description="not_started | in_progress | implemented",
    )


class UpdateReadinessStepBody(BaseModel):
    """Partial update for one readiness step — every field is optional,
    but at least one must be given (the service refuses an empty update).
    Dates are ISO 8601; ``observation_months`` is 3–12 and only applies
    to the observation-window-start step."""

    status: str | None = Field(
        default=None,
        description="not_started | in_progress | blocked | complete",
    )
    owner: str | None = Field(default=None, max_length=200)
    evidence_link: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=5000)
    report_reference: str | None = Field(default=None, max_length=500)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    observation_months: int | None = Field(default=None, ge=3, le=12)


class CreateReportRequestBody(BaseModel):
    requester_name: str = Field(..., min_length=1, max_length=200)
    requester_email: str = Field(..., min_length=3, max_length=320)
    organisation: str = Field(..., min_length=1, max_length=200)


class UpdateReportRequestBody(BaseModel):
    status: str = Field(
        ...,
        description="requested | under_nda | fulfilled | declined — "
        "fulfilled is refused until a Type II report exists",
    )


class PublishEvalReportBody(BaseModel):
    period: str | None = Field(
        default=None,
        description="YYYY-QN (e.g. 2026-Q4). Defaults to the current quarter.",
    )
