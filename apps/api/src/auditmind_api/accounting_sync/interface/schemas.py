"""Request schemas for the Accounting Sync context."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CallbackRequest(BaseModel):
    """Completes the OAuth2 connect flow.

    ``state`` is the state the connect endpoint returned; ``code`` is the
    authorisation code the provider redirected back with; ``tenant_id`` is
    the QuickBooks realm id (``realmId``) or the MYOB company-file GUID
    (``businessId``) from that same redirect — required, because neither
    provider lists companies for this app.
    """

    state: str = Field(min_length=1)
    code: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
