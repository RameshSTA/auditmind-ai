"""Request schemas for the Xero Sync routes.

Responses are plain dicts built by the router's ``_xxx_response`` helpers
(the same convention the risk router follows): the reconciliation proof
carries ``Decimal`` values that serialise as strings, and the connection
view carries datetimes — both are easier to shape explicitly than to force
through a response model.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CallbackRequest(BaseModel):
    """The OAuth2 callback payload: the authorisation ``code`` Xero issued,
    the ``state`` this flow issued (verified against the stored state), and
    the ``tenant_id`` when the login authorises more than one organisation."""

    code: str = Field(min_length=1)
    state: str = Field(min_length=1)
    tenant_id: str | None = None


class TierRequest(BaseModel):
    """The operator-declared Xero tier (``unknown`` / ``starter`` /
    ``standard`` / ``premium``). Xero exposes no tier on its API, so this is
    a human declaration from the organisation's actual subscription — it only
    ever raises the daily budget above the conservative 1,000/day default,
    and it never enables the Journals endpoint."""

    tier: str = Field(min_length=1)
