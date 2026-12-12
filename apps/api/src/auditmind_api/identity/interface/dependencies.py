"""FastAPI dependencies wiring the Identity context into the request lifecycle.

This is the only layer in the identity context allowed to import FastAPI — the ``interface/``
layer.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.identity.application.auth_service import AuthWaveService
from auditmind_api.identity.application.services import IdentityService
from auditmind_api.identity.domain.auth_entities import ProviderConfig
from auditmind_api.identity.domain.entities import EngagementMembership, EngagementRole, User
from auditmind_api.identity.infrastructure.attestation_trust import load_trust_policy
from auditmind_api.identity.infrastructure.audit_recorder import PostgresAuditTrailRecorder
from auditmind_api.identity.infrastructure.auth_repositories import (
    PostgresChallengeStore,
    PostgresEngagementMfaRepository,
    PostgresLoginEventRecorder,
    PostgresRecoveryCodeRepository,
    PostgresSessionRepository,
    PostgresSsoIdentityRepository,
    PostgresTotpRepository,
    PostgresWebAuthnCredentialRepository,
)
from auditmind_api.identity.infrastructure.oidc import OidcClient
from auditmind_api.identity.infrastructure.repository import (
    PostgresCredentialRepository,
    PostgresEngagementMembershipRepository,
    PostgresUserRepository,
)
from auditmind_api.identity.infrastructure.security import (
    BcryptPasswordHasher,
    PostgresRlsContextBinder,
)
from auditmind_api.identity.infrastructure.totp_cipher import (
    FernetTotpSecretCipher,
    parse_key_ring,
)
from auditmind_api.identity.infrastructure.webauthn import CryptographyWebAuthnVerifier
from auditmind_api.shared.auth import AuthenticatedUser, get_current_user
from auditmind_api.shared.database import get_db_session, set_rls_user_context
from auditmind_api.shared.errors import RateLimitError
from auditmind_api.shared.rate_limit import default_limiter
from auditmind_api.shared.settings import Settings, get_settings


async def _enforce_user_rate_limit(*, user_id: str, settings: Settings) -> None:
    """Per-user bucket — runs after the caller is authenticated and resolved to
    a DB user, so the key is a verified id, never a token claim. Raises the
    typed 429 (with ``Retry-After``) the error handler turns into RFC 7807."""
    if not settings.rate_limit_enabled:
        return
    key = f"user:{user_id}"
    if not await default_limiter.allow(key, limit=settings.rate_limit_per_user_per_minute):
        retry_after = await default_limiter.retry_after_seconds(key)
        raise RateLimitError(
            f"Rate limit exceeded for this user ({settings.rate_limit_per_user_per_minute} "
            "requests/minute). Slow down and retry.",
            retry_after_seconds=retry_after,
        )


async def _enforce_engagement_rate_limit(*, engagement_id: str, settings: Settings) -> None:
    """Per-engagement bucket — same shape as the per-user bucket, keyed on the
    engagement the membership check just verified."""
    if not settings.rate_limit_enabled:
        return
    key = f"engagement:{engagement_id}"
    if not await default_limiter.allow(key, limit=settings.rate_limit_per_engagement_per_minute):
        retry_after = await default_limiter.retry_after_seconds(key)
        raise RateLimitError(
            f"Rate limit exceeded for this engagement "
            f"({settings.rate_limit_per_engagement_per_minute} requests/minute). "
            "Slow down and retry.",
            retry_after_seconds=retry_after,
        )


def get_identity_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> IdentityService:
    return IdentityService(
        user_repository=PostgresUserRepository(session),
        membership_repository=PostgresEngagementMembershipRepository(session),
        credential_repository=PostgresCredentialRepository(session),
        password_hasher=BcryptPasswordHasher(),
        rls_context_binder=PostgresRlsContextBinder(session),
        default_engagement_id=settings.default_engagement_id,
        audit_recorder=PostgresAuditTrailRecorder(session),
    )


def get_auth_wave_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthWaveService:
    """Builds the auth-wave service. The TOTP cipher is wired only when a Fernet key is
    configured — without one, enrolment refuses cleanly (see ``AuthWaveService``) instead of
    storing a secret in the clear; every other auth-wave endpoint keeps working. The versioned
    ring (``AUDITMIND_TOTP_ENCRYPTION_KEYS``) takes precedence over the single key."""
    try:
        if settings.totp_encryption_keys:
            totp_cipher = FernetTotpSecretCipher(
                key_ring=parse_key_ring(settings.totp_encryption_keys)
            )
        elif settings.totp_encryption_key:
            totp_cipher = FernetTotpSecretCipher(settings.totp_encryption_key)
        else:
            totp_cipher = None
    except Exception:
        totp_cipher = None
    try:
        attestation_policy = load_trust_policy(
            allow_none=settings.webauthn_attestation_allow_none,
            require_trusted_root=settings.webauthn_attestation_require_trusted_root,
            roots_path=settings.webauthn_attestation_roots_path or None,
        )
    except ValueError as exc:
        # A misconfigured trust store fails closed at wiring (startup validation in
        # ``validate_startup_configuration`` normally catches this first).
        raise RuntimeError(f"Invalid passkey attestation trust configuration: {exc}") from exc
    provider_configs = {
        "google": ProviderConfig(
            provider="google",
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret,
            redirect_uri=settings.google_redirect_uri,
        ),
        "microsoft": ProviderConfig(
            provider="microsoft",
            client_id=settings.microsoft_client_id,
            client_secret=settings.microsoft_client_secret,
            redirect_uri=settings.microsoft_redirect_uri,
            tenant=settings.microsoft_tenant,
        ),
    }
    return AuthWaveService(
        user_repository=PostgresUserRepository(session),
        membership_repository=PostgresEngagementMembershipRepository(session),
        credential_repository=PostgresCredentialRepository(session),
        password_hasher=BcryptPasswordHasher(),
        passkey_repository=PostgresWebAuthnCredentialRepository(session),
        totp_repository=PostgresTotpRepository(session),
        recovery_code_repository=PostgresRecoveryCodeRepository(session),
        session_repository=PostgresSessionRepository(session),
        sso_repository=PostgresSsoIdentityRepository(session),
        engagement_mfa_repository=PostgresEngagementMfaRepository(session),
        challenge_store=PostgresChallengeStore(session),
        webauthn_verifier=CryptographyWebAuthnVerifier(trust_policy=attestation_policy),
        provider_configs=provider_configs,
        oidc_client_factory=lambda config: OidcClient(config),
        rp_id=settings.webauthn_rp_id,
        rp_name=settings.webauthn_rp_name,
        origin=settings.webauthn_origin,
        refresh_token_ttl_days=settings.refresh_token_ttl_days,
        default_engagement_id=settings.default_engagement_id,
        totp_cipher=totp_cipher,
        rls_context_binder=PostgresRlsContextBinder(session),
        login_event_recorder=PostgresLoginEventRecorder(session),
        audit_recorder=PostgresAuditTrailRecorder(session),
    )


async def get_current_db_user(
    auth_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    identity_service: IdentityService = Depends(get_identity_service),
    settings: Settings = Depends(get_settings),
) -> User:
    """Resolves (or JIT-provisions) the internal ``identity.users`` row for the validated Entra
    identity, then binds the Row-Level Security context for every subsequent query in this
    request's transaction.

    ``display_name``/``email`` are populated from the token subject as a placeholder — enriching
    them from Microsoft Graph is explicitly out of scope for now. Using the subject here is an
    honest placeholder value, not a silent fabrication of data that looks real.
    """
    user = await identity_service.resolve_or_provision_user(
        entra_object_id=auth_user.subject,
        display_name=auth_user.subject,
        email="",
    )
    await _enforce_user_rate_limit(user_id=user.id, settings=settings)
    await set_rls_user_context(session, user_id=user.id)
    return user


def require_engagement_member(
    *allowed_roles: EngagementRole,
) -> Callable[..., Coroutine[Any, Any, EngagementMembership]]:
    """FastAPI dependency factory that ensures engagement scope is always re-checked against the
    database, never trusted from the JWT.

    Usage: ``Depends(require_engagement_member())`` for "any member", or
    ``Depends(require_engagement_member(EngagementRole.AUDITOR, EngagementRole.CAE))`` to
    additionally restrict by role within the engagement. Relies on FastAPI's path-parameter
    injection — the route this is used on must declare ``{engagement_id}`` in its path.
    """

    async def _check(
        engagement_id: str,
        db_user: User = Depends(get_current_db_user),
        identity_service: IdentityService = Depends(get_identity_service),
        settings: Settings = Depends(get_settings),
    ) -> EngagementMembership:
        roles = frozenset(allowed_roles) if allowed_roles else None
        membership = await identity_service.require_membership(
            user_id=db_user.id, engagement_id=engagement_id, allowed_roles=roles
        )
        # Per-engagement bucket, enforced only after membership is verified —
        # a non-member never consumes the engagement's budget, and a member's
        # burst is charged to the engagement they actually used.
        await _enforce_engagement_rate_limit(
            engagement_id=membership.engagement_id, settings=settings
        )
        return membership

    return _check
