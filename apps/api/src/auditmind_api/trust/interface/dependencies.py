"""FastAPI dependencies wiring the Trust Pack context into the request lifecycle.

Two trust-wide gates, both built on the identity context's own membership
records (never trusted from the JWT):

* ``require_trust_member`` — the caller belongs to at least one engagement.
  The Trust Centre is firm-level, but it is still for members: a caller with
  no engagement cannot read it. Returns the user plus an *anchor*
  engagement — the caller's first membership — which global audit events
  are recorded against (the trail is engagement-scoped; see the service's
  module docstring).
* ``require_trust_admin`` — the caller holds the Admin engagement role on
  at least one engagement. That is the platform's admin: there is no global
  admin role, so "admin-only editing" means Admin on some engagement. The
  anchor is the first engagement where they hold Admin.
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
from auditmind_api.shared.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.shared.database import get_db_session
from auditmind_api.shared.errors import AuthorizationError
from auditmind_api.trust.application.services import TrustService
from auditmind_api.trust.infrastructure.constitution_lookup import (
    PostgresConstitutionLookup,
)
from auditmind_api.trust.infrastructure.registry_lookup import (
    PostgresRegistryEvalLookup,
)
from auditmind_api.trust.infrastructure.repository import PostgresTrustRepository


@dataclass(frozen=True)
class TrustActor:
    """An authenticated trust-centre caller: who they are, and which
    engagement their global audit events anchor to."""

    user: User
    anchor_engagement_id: str


def get_trust_service(
    session: AsyncSession = Depends(get_db_session),
) -> TrustService:
    return TrustService(
        repository=PostgresTrustRepository(session),
        registry_lookup=PostgresRegistryEvalLookup(session),
        constitution_lookup=PostgresConstitutionLookup(session),
        audit_recorder=PostgresAuditTrailRecorder(session),
    )


async def require_trust_member(
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> TrustActor:
    memberships = await identity_service.list_current_user_memberships()
    if not memberships:
        raise AuthorizationError(
            "The Trust Centre is for engagement members: this account " "belongs to no engagement."
        )
    return TrustActor(user=db_user, anchor_engagement_id=memberships[0].engagement_id)


async def require_trust_admin(
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> TrustActor:
    memberships = await identity_service.list_current_user_memberships()
    admin = next((m for m in memberships if m.role is EngagementRole.ADMIN), None)
    if admin is None:
        raise AuthorizationError(
            "Only an Admin (on some engagement) may perform this trust " "action."
        )
    return TrustActor(user=db_user, anchor_engagement_id=admin.engagement_id)


async def require_trust_editor(
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> TrustActor:
    """The readiness-tracker edit gate: Admin or Compliance Manager on
    some engagement. The Compliance Manager runs the firm's compliance
    work, so they edit the tracker alongside the Admin; Auditors, Fraud
    Analysts and the CAE read it but do not move it. The anchor is the
    first engagement where the caller holds either role."""
    memberships = await identity_service.list_current_user_memberships()
    editor = next(
        (
            m
            for m in memberships
            if m.role in (EngagementRole.ADMIN, EngagementRole.COMPLIANCE_MANAGER)
        ),
        None,
    )
    if editor is None:
        raise AuthorizationError(
            "Only an Admin or Compliance Manager (on some engagement) may "
            "edit the readiness tracker."
        )
    return TrustActor(user=db_user, anchor_engagement_id=editor.engagement_id)
