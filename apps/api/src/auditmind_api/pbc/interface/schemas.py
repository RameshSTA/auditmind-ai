"""Pydantic request/response schemas for the PBC portal routes.

Response shapes are plain dicts built in the router (like the Xero routes),
so this module holds only the request bodies FastAPI validates.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class CreateRequestBody(BaseModel):
    period_label: str = Field(default="current", max_length=64)
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=4000)
    document_type_expected: str = Field(default="document", max_length=64)
    assignee_name: str = Field(default="", max_length=200)
    assignee_email: str = Field(default="", max_length=255)
    due_date: date | None = None
    priority: str = Field(default="medium", pattern="^(low|medium|high)$")


class WaiveRequestBody(BaseModel):
    reason: str = Field(default="", max_length=1000)


class CreateTemplateBody(BaseModel):
    name: str = Field(default="", max_length=255)
    period_label: str = Field(min_length=1, max_length=64)
    new_period_label: str = Field(min_length=1, max_length=64)


class RollForwardBody(BaseModel):
    period_label: str = Field(min_length=1, max_length=64)
    due_date: date | None = None


class CreateMagicLinkBody(BaseModel):
    assignee_email: str = Field(min_length=3, max_length=255)
    assignee_name: str = Field(default="", max_length=200)


class CommentBody(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class RejectPrescreenBody(BaseModel):
    reason: str = Field(default="", max_length=1000)


class ScheduleReminderBody(BaseModel):
    kind: str = Field(default="due_soon", pattern="^(due_soon|overdue)$")
    scheduled_for: datetime


class InboundEmailBody(BaseModel):
    """One email-forwarded upload, as delivered by the deployment's mail
    service (see docs/pbc-portal-wave3.md). ``content_base64`` is the
    attachment bytes; the service verifies the HMAC signature header before
    this body is trusted."""

    request_id: str = Field(min_length=1)
    from_email: str = Field(min_length=3, max_length=255)
    filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="application/pdf", max_length=128)
    content_base64: str = Field(min_length=1)
