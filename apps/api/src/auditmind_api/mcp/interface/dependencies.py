"""FastAPI dependencies wiring the MCP tool layer context into the request lifecycle.

Two gates, both built on the identity context's own membership records
(never trusted from the JWT) — the same pattern the Trust Pack
context's ``require_trust_member`` / ``require_trust_admin`` use, kept
local to this context because the import-linter contract forbids one
peer context from importing another:

* ``require_mcp_member`` — the caller belongs to at least one
  engagement. The built-in server catalogue and the external-server
  allow-list are firm-level metadata, but they are still for members.
* ``require_mcp_admin`` — the caller holds the Admin engagement role
  on at least one engagement. Adding or disabling an external MCP
  server is an admin act: it lets AuditMind reach out to a client's
  system, so it is not a per-engagement decision.

The service factory builds *nothing* here: the readers and the draft
sink are cross-context bridges, and this context may not import the
composition-root module that builds them (import-linter follows the
transitive path). The wired service comes from the application factory
— ``main.py`` overrides this dependency with the composition root's
``build_mcp_service``. A service built by this factory fails closed
instead of silently running with no readers.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.identity.application.services import IdentityService
from auditmind_api.identity.domain.entities import EngagementRole, User
from auditmind_api.identity.interface.dependencies import (
    get_current_db_user,
    get_identity_service,
)
from auditmind_api.mcp.application.services import McpService
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.errors import AuthorizationError


@dataclass(frozen=True)
class McpActor:
    """An authenticated MCP caller: who they are, and which engagement
    their firm-level audit events anchor to."""

    user: User
    anchor_engagement_id: str


def get_mcp_service(
    session: AsyncSession = Depends(get_db_session),  # noqa: ARG001 — signature kept for the override
) -> McpService:
    raise NotImplementedError(
        "The MCP service is wired by the composition root "
        "(composition.mcp_bridges.build_mcp_service) via main.py's "
        "dependency override; this factory must never serve a request."
    )


async def require_mcp_member(
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> McpActor:
    memberships = await identity_service.list_current_user_memberships()
    if not memberships:
        raise AuthorizationError(
            "The MCP tool layer is for engagement members: this account "
            "belongs to no engagement."
        )
    return McpActor(user=db_user, anchor_engagement_id=memberships[0].engagement_id)


async def require_mcp_admin(
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> McpActor:
    memberships = await identity_service.list_current_user_memberships()
    admin = next((m for m in memberships if m.role is EngagementRole.ADMIN), None)
    if admin is None:
        raise AuthorizationError(
            "Only an Admin (on some engagement) may change the external " "MCP server allow-list."
        )
    return McpActor(user=db_user, anchor_engagement_id=admin.engagement_id)
