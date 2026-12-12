"""HTTP routes for the identity bounded context — self-service auth, caller identity, and
engagement membership/roster reads. Moved out of ``main.py`` so this context's routes live
alongside its own ``dependencies.py``/``schemas.py``, matching every other layer of this context's
hexagonal split."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.identity.application.auth_service import AuthWaveService
from auditmind_api.identity.application.services import IdentityService
from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    EngagementRosterEntry,
    User,
)
from auditmind_api.identity.interface.dependencies import (
    get_auth_wave_service,
    get_current_db_user,
    get_identity_service,
    require_engagement_member,
)
from auditmind_api.identity.interface.schemas import (
    AccessReviewRequest,
    AddMemberRequest,
    AuthIdentityResponse,
    LoginRequest,
    RegisterRequest,
)
from auditmind_api.shared.auth import AuthenticatedUser, get_current_user
from auditmind_api.shared.database import get_db_session, set_rls_user_context
from auditmind_api.shared.errors import AuthorizationError, NotFoundError
from auditmind_api.shared.roles import CAN_MANAGE_MEMBERSHIP
from auditmind_api.shared.settings import Settings, get_settings

router = APIRouter(tags=["identity"])


def _roster_entry_response(entry: EngagementRosterEntry) -> dict[str, object]:
    return {
        "user_id": entry.user_id,
        "display_name": entry.display_name,
        "email": entry.email,
        "role": entry.role.value,
        "granted_at": entry.granted_at.isoformat(),
    }


@router.post("/v1/auth/register", status_code=201)
async def register(
    body: RegisterRequest,
    identity_service: IdentityService = Depends(get_identity_service),
    settings: Settings = Depends(get_settings),
) -> AuthIdentityResponse:
    """Self-service signup: creates a real account (``identity.users`` + a bcrypt-hashed
    ``identity.credentials`` row) and auto-joins the demo engagement with the chosen role.

    Deliberately unauthenticated (no ``Depends(get_current_user)``) — this *is* the entry
    point that creates the identity a later request would authenticate as. The caller (the
    Next.js BFF) uses the returned ``subject`` to mint this identity's own session token,
    exactly as it would for a validated Entra identity; this API never mints tokens itself.

    Closed with 403 when ``AUDITMIND_SELF_SIGNUP_ENABLED=false`` (private deployments).
    """
    if not settings.self_signup_enabled:
        raise AuthorizationError("Self-service signup is disabled on this deployment.")
    user, membership = await identity_service.register(
        email=body.email,
        password=body.password,
        display_name=body.display_name,
        role=body.role,
    )
    return AuthIdentityResponse(
        subject=user.entra_object_id,
        display_name=user.display_name,
        email=user.email,
        engagement_id=membership.engagement_id,
        role=membership.role.value,
    )


@router.post("/v1/auth/login")
async def login(
    body: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    identity_service: IdentityService = Depends(get_identity_service),
    settings: Settings = Depends(get_settings),
    auth_service: AuthWaveService = Depends(get_auth_wave_service),
) -> AuthIdentityResponse:
    """Verifies email/password against ``identity.credentials`` and returns the identity for
    the BFF to mint a session token for — see ``register`` above for why this API never mints
    tokens itself.

    If the account has TOTP MFA enabled, or the default engagement requires MFA, no session
    is issued here: the response carries ``mfa_required=true`` and a single-use
    ``mfa_challenge_id`` for ``POST /v1/auth/login/mfa``. Otherwise the response also
    carries the refresh-token session (``refresh_token``/``session_id``) the BFF stores."""
    outcome = await auth_service.login_with_password(
        email=body.email,
        password=body.password,
        ip_address=request.client.host if request.client else "unknown",
        user_agent=request.headers.get("user-agent", ""),
    )
    # Binds RLS before the membership lookup below — same requirement as every other
    # RLS-protected read: without this, the row exists but is invisible.
    await set_rls_user_context(session, user_id=outcome.user.id)
    membership = await identity_service.get_membership(
        user_id=outcome.user.id, engagement_id=settings.default_engagement_id
    )
    return AuthIdentityResponse(
        subject=outcome.user.entra_object_id,
        display_name=outcome.user.display_name,
        email=outcome.user.email,
        engagement_id=membership.engagement_id if membership else None,
        role=membership.role.value if membership else None,
        mfa_required=outcome.mfa_required,
        mfa_challenge_id=outcome.challenge_id,
        refresh_token=outcome.refresh_token,
        session_id=outcome.session.id if outcome.session else None,
    )


@router.get("/v1/me")
async def whoami(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, object]:
    """Returns the caller's validated identity.

    Useful as an end-to-end smoke test for the auth middleware, and as the first concrete
    example other bounded contexts follow when they need the current user.
    """
    return {
        "subject": user.subject,
        "roles": sorted(user.roles),
        "tenant_id": user.tenant_id,
    }


@router.get("/v1/me/engagements")
async def my_engagements(
    db_user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> list[dict[str, str]]:
    """Lists the caller's own engagement memberships, each carrying the engagement's real name —
    so the frontend never has to fall back to displaying a bare id.

    Returns only the caller's own rows purely because Postgres RLS enforces it — the query
    issued here has no ``WHERE user_id = ...`` clause of its own to get wrong.
    """
    engagements = await identity_service.list_current_user_engagements()
    return [
        {"engagement_id": e.engagement_id, "name": e.name, "role": e.role.value}
        for e in engagements
    ]


@router.get("/v1/engagements/{engagement_id}/membership")
async def my_engagement_membership(
    membership: EngagementMembership = Depends(require_engagement_member()),
) -> dict[str, str]:
    """Returns the caller's role on a specific engagement, or a 403 if they aren't a member —
    the concrete end-to-end proof that engagement scope is always re-checked against the
    database."""
    return {"engagement_id": membership.engagement_id, "role": membership.role.value}


@router.get("/v1/engagements/{engagement_id}")
async def get_engagement(
    engagement_id: str,
    _membership: EngagementMembership = Depends(require_engagement_member()),
    identity_service: IdentityService = Depends(get_identity_service),
) -> dict[str, str]:
    """This engagement's real name (and the caller's role on it) — the breadcrumb and any other
    surface that would otherwise have nothing but a bare id to show."""
    engagement = await identity_service.get_current_user_engagement(engagement_id)
    if engagement is None:
        raise NotFoundError(f"Engagement {engagement_id} not found.")
    return {
        "engagement_id": engagement.engagement_id,
        "name": engagement.name,
        "role": engagement.role.value,
    }


@router.get("/v1/engagements/{engagement_id}/members")
async def list_engagement_members(
    membership: EngagementMembership = Depends(require_engagement_member()),
    identity_service: IdentityService = Depends(get_identity_service),
) -> list[dict[str, object]]:
    """Administration's roster view — every member of this engagement and their role. Any
    member may call this (same "any member" gate as the membership/evidence/findings routes),
    not just Admin/CAE: seeing who else has access to an engagement you're already in isn't a
    privileged action, it's the same visibility a shared workspace's member list always has.
    The ``engagement_members_engagement_roster`` RLS policy is what actually enforces that a
    non-member sees nothing, regardless of what this route's own membership check does."""
    roster = await identity_service.list_engagement_roster(membership.engagement_id)
    return [_roster_entry_response(entry) for entry in roster]


@router.post("/v1/engagements/{engagement_id}/members", status_code=201)
async def add_engagement_member(
    body: AddMemberRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_MANAGE_MEMBERSHIP)),
    user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> dict[str, object]:
    """Adds an existing user (by email) to the engagement. Compliance Manager
    / CAE only, at the route and again at the database — the
    ``engagement_members_admin_insert`` RLS policy rejects the insert for
    anyone else, whatever this route is passed. The Admin role is the one
    exception to "any role may be granted here": only an existing Admin may
    grant Admin, and this route never admits an Admin actor (see
    ``CAN_MANAGE_MEMBERSHIP``), so an Admin grant through this endpoint is
    always refused — the service enforces the same rule again for any other
    caller."""
    if body.role is EngagementRole.ADMIN and membership.role is not EngagementRole.ADMIN:
        raise AuthorizationError("Only an existing Admin may grant the Admin role.")
    created = await identity_service.add_engagement_member(
        engagement_id=membership.engagement_id,
        email=body.email,
        role=body.role,
        actor_id=user.id,
    )
    return {
        "user_id": created.user_id,
        "engagement_id": created.engagement_id,
        "role": created.role.value,
        "granted_at": created.granted_at.isoformat(),
    }


@router.delete("/v1/engagements/{engagement_id}/members/{user_id}")
async def remove_engagement_member(
    user_id: str,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_MANAGE_MEMBERSHIP)),
    user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> dict[str, object]:
    """Removes a member. Compliance Manager / CAE only; you cannot remove
    yourself, and the last member cannot be removed."""
    await identity_service.remove_engagement_member(
        engagement_id=membership.engagement_id,
        user_id=user_id,
        actor_id=user.id,
    )
    return {"removed": True, "user_id": user_id}


@router.post("/v1/engagements/{engagement_id}/members/access-review")
async def record_access_review(
    body: AccessReviewRequest,
    membership: EngagementMembership = Depends(require_engagement_member(*CAN_MANAGE_MEMBERSHIP)),
    user: User = Depends(get_current_db_user),
    identity_service: IdentityService = Depends(get_identity_service),
) -> dict[str, object]:
    """Certifies that the listed members still need access. Changes nothing —
    it records one append-only ``identity.access_reviewed`` audit event per
    reviewed member, so a later auditor can reconstruct who certified what,
    and when."""
    reviewed = await identity_service.record_access_review(
        engagement_id=membership.engagement_id,
        user_ids=body.user_ids,
        actor_id=user.id,
    )
    return {"reviewed_user_ids": reviewed}
