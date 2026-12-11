"""HTTP routes for the auth wave — passkeys, TOTP MFA, sessions, and SSO.

Every route here is thin: it resolves the caller (or reads the unauthenticated ceremony
payload), calls one ``AuthWaveService`` method, and shapes the result. Auth decisions live in
the service; this layer owns only HTTP concerns (status codes, request parsing, client
address extraction).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.identity.application.auth_service import AuthWaveService
from auditmind_api.identity.domain.entities import EngagementRole, User
from auditmind_api.identity.interface.auth_schemas import (
    MfaCompleteRequest,
    MfaRequirementRequest,
    MfaRequirementResponse,
    PasskeyLoginFinishRequest,
    PasskeyLoginStartRequest,
    PasskeyRegistrationFinishRequest,
    PasskeySummary,
    RecoveryCodesRegenerateRequest,
    RecoveryCodesResponse,
    RefreshRequest,
    SessionResponse,
    SessionSummary,
    SsoCallbackRequest,
    SsoProviderStatus,
    SsoStartResponse,
    TotpConfirmRequest,
    TotpDisableRequest,
    TotpEnrolmentResponse,
    TotpForceReenrolRequest,
    TotpStatusResponse,
)
from auditmind_api.identity.interface.dependencies import (
    get_auth_wave_service,
    get_current_db_user,
    require_engagement_member,
)
from auditmind_api.shared.database import get_db_session, set_rls_user_context
from auditmind_api.shared.settings import Settings, get_settings

router = APIRouter(tags=["auth"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _user_agent(request: Request) -> str:
    return request.headers.get("user-agent", "")


async def _session_response_with_membership(
    service: AuthWaveService,
    outcome: object,
    *,
    session: AsyncSession,
    settings: Settings,
) -> SessionResponse:
    """Builds the session payload including the caller's engagement/role on the default
    engagement (bound under that user's RLS context, like every other membership read)."""
    from auditmind_api.identity.application.auth_service import SessionOutcome
    from auditmind_api.identity.infrastructure.repository import (
        PostgresEngagementMembershipRepository,
    )

    assert isinstance(outcome, SessionOutcome)
    await set_rls_user_context(session, user_id=outcome.user.id)
    membership = await PostgresEngagementMembershipRepository(session).get_membership(
        user_id=outcome.user.id, engagement_id=settings.default_engagement_id
    )
    return SessionResponse(
        subject=outcome.user.entra_object_id,
        display_name=outcome.user.display_name,
        email=outcome.user.email,
        engagement_id=membership.engagement_id if membership else None,
        role=membership.role.value if membership else None,
        refresh_token=outcome.refresh_token,
        session_id=outcome.session.id,
    )


@router.get("/v1/auth/sso/providers")
async def list_sso_providers(
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> list[SsoProviderStatus]:
    """Which SSO providers are configured in this deployment — the login page reads this to
    decide whether the Google/Microsoft buttons are enabled or honestly disabled."""
    return [
        SsoProviderStatus(provider=str(p["provider"]), configured=bool(p["configured"]))
        for p in service.list_sso_providers()
    ]


@router.get("/v1/auth/sso/{provider}/start")
async def start_sso(
    provider: str,
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> SsoStartResponse:
    """Starts the OIDC authorization-code + PKCE flow: returns the URL to redirect the browser
    to and the server-side challenge id the BFF keeps in a short-lived cookie for the
    callback. Refuses (422) when the provider is not configured."""
    outcome = await service.start_sso(provider)
    return SsoStartResponse(
        authorization_url=outcome.authorization_url,
        state=outcome.state,
        challenge_id=outcome.challenge_id,
    )


@router.post("/v1/auth/sso/{provider}/callback")
async def finish_sso(
    provider: str,
    body: SsoCallbackRequest,
    request: Request,
    service: AuthWaveService = Depends(get_auth_wave_service),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    """Completes the OIDC flow: exchanges the code, verifies the ID token (signature, issuer,
    audience, nonce), links or provisions the local user, and issues a session."""
    outcome = await service.finish_sso(
        provider=provider,
        code=body.code,
        state=body.state,
        challenge_id=body.challenge_id,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )
    return await _session_response_with_membership(
        service, outcome, session=session, settings=settings
    )


@router.post("/v1/auth/login/mfa")
async def complete_mfa_login(
    body: MfaCompleteRequest,
    request: Request,
    service: AuthWaveService = Depends(get_auth_wave_service),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    """Second step of a password login that required MFA: verifies the TOTP code (or a
    single-use recovery code) against the single-use challenge from ``POST /v1/auth/login``,
    then issues the session."""
    outcome = await service.complete_mfa_login(
        challenge_id=body.challenge_id,
        code=body.code,
        recovery_code=body.recovery_code,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )
    return await _session_response_with_membership(
        service, outcome, session=session, settings=settings
    )


@router.post("/v1/auth/refresh")
async def refresh_session(
    body: RefreshRequest,
    request: Request,
    service: AuthWaveService = Depends(get_auth_wave_service),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    """Rotates a refresh token: the presented token is revoked and a fresh one issued in the
    same family. Presenting an already-rotated token revokes the whole family (reuse
    detection) and fails."""
    outcome = await service.refresh_session(
        refresh_token=body.refresh_token,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )
    return await _session_response_with_membership(
        service, outcome, session=session, settings=settings
    )


# --- Passkeys --------------------------------------------------------------------------


@router.post("/v1/auth/passkeys/registration/start")
async def start_passkey_registration(
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    """Starts passkey registration: returns the WebAuthn creation options and the server-side
    challenge id the finish call must present back."""
    return await service.start_passkey_registration(user)


@router.post("/v1/auth/passkeys/registration/finish", status_code=201)
async def finish_passkey_registration(
    body: PasskeyRegistrationFinishRequest,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> PasskeySummary:
    """Finishes passkey registration: verifies the attestation (challenge, origin, rpIdHash,
    attestation statement) and stores the credential."""
    credential = await service.finish_passkey_registration(
        user_id=user.id,
        challenge_id=body.challenge_id,
        client_data_json=body.client_data_json,
        attestation_object=body.attestation_object,
        transports=tuple(body.transports),
        name=body.name,
    )
    return _passkey_summary(credential)


@router.get("/v1/auth/passkeys")
async def list_passkeys(
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> list[PasskeySummary]:
    return [_passkey_summary(c) for c in await service.list_passkeys(user.id)]


@router.delete("/v1/auth/passkeys/{credential_id}")
async def delete_passkey(
    credential_id: str,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    await service.delete_passkey(user_id=user.id, credential_id=credential_id)
    return {"removed": True, "credential_id": credential_id}


def _passkey_summary(credential: object) -> PasskeySummary:
    from auditmind_api.identity.domain.auth_entities import WebAuthnCredential

    assert isinstance(credential, WebAuthnCredential)
    return PasskeySummary(
        credential_id=credential.credential_id,
        name=credential.name,
        transports=list(credential.transports),
        sign_count=credential.sign_count,
        created_at=credential.created_at.isoformat() if credential.created_at else None,
        last_used_at=credential.last_used_at.isoformat() if credential.last_used_at else None,
    )


@router.post("/v1/auth/passkeys/login/start")
async def start_passkey_login(
    body: PasskeyLoginStartRequest,
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    """Starts passkey sign-in. With an email, the options list that user's credentials; without
    one, the authenticator may offer any discoverable credential on the device."""
    return await service.start_passkey_login(body.email)


@router.post("/v1/auth/passkeys/login/finish")
async def finish_passkey_login(
    body: PasskeyLoginFinishRequest,
    request: Request,
    service: AuthWaveService = Depends(get_auth_wave_service),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SessionResponse:
    """Finishes passkey sign-in: verifies the assertion (challenge, origin, rpIdHash,
    signature, sign-count increase) and issues a session. A passkey with user verification
    satisfies an engagement MFA requirement on its own."""
    outcome = await service.finish_passkey_login(
        challenge_id=body.challenge_id,
        credential_id=body.credential_id,
        client_data_json=body.client_data_json,
        authenticator_data=body.authenticator_data,
        signature=body.signature,
        ip_address=_client_ip(request),
        user_agent=_user_agent(request),
    )
    return await _session_response_with_membership(
        service, outcome, session=session, settings=settings
    )


# --- TOTP MFA ----------------------------------------------------------------------------


@router.post("/v1/auth/mfa/totp/enrol")
async def start_totp_enrolment(
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> TotpEnrolmentResponse:
    """Starts TOTP enrolment: returns the secret + provisioning URI once. The enrolment is
    unverified until ``confirm`` proves possession with a code."""
    outcome = await service.start_totp_enrolment(user)
    return TotpEnrolmentResponse(secret=outcome.secret, provisioning_uri=outcome.provisioning_uri)


@router.post("/v1/auth/mfa/totp/confirm")
async def confirm_totp_enrolment(
    body: TotpConfirmRequest,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> RecoveryCodesResponse:
    """Confirms TOTP enrolment with a code from the authenticator app. Returns the ten
    single-use recovery codes — shown once, never stored in the clear."""
    codes = await service.confirm_totp_enrolment(user_id=user.id, code=body.code)
    return RecoveryCodesResponse(recovery_codes=codes)


@router.get("/v1/auth/mfa/totp/status")
async def totp_status(
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> TotpStatusResponse:
    status = await service.totp_status(user.id)
    return TotpStatusResponse(
        enabled=status.enabled,
        enrolment_in_progress=status.enrolment_in_progress,
        recovery_codes_remaining=status.recovery_codes_remaining,
        key_rotation_pending=status.key_rotation_pending,
    )


@router.post("/v1/auth/mfa/totp/disable")
async def disable_totp(
    body: TotpDisableRequest,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    await service.disable_totp(user_id=user.id, code=body.code)
    return {"disabled": True}


@router.post("/v1/auth/mfa/totp/force-reenrol")
async def force_totp_reenrolment(
    body: TotpForceReenrolRequest,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    """Forced TOTP re-enrolment — only when the old Fernet key is destroyed or lost and the
    stored secret can never be decrypted again. Deletes the enrolment and all recovery codes
    (audited as ``mfa.totp.forced_reenrolment`` with the supplied reason); the user must enrol
    a fresh authenticator app afterwards. Requires the user's password, so a stolen session
    alone cannot strip MFA. This is not the normal rotation path — normal rotation keeps the
    old key in the ring and re-encrypts on the next successful verification."""
    await service.force_totp_reenrolment(
        user_id=user.id, password=body.password, reason=body.reason
    )
    return {"reenrolment_required": True}


@router.post("/v1/auth/mfa/recovery-codes/regenerate")
async def regenerate_recovery_codes(
    body: RecoveryCodesRegenerateRequest,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> RecoveryCodesResponse:
    codes = await service.regenerate_recovery_codes(user_id=user.id, code=body.code)
    return RecoveryCodesResponse(recovery_codes=codes)


# --- Sessions ----------------------------------------------------------------------------


@router.get("/v1/me/sessions")
async def list_sessions(
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> list[SessionSummary]:
    sessions = await service.list_sessions(user.id)
    return [
        SessionSummary(
            session_id=s.id,
            device_label=s.device_label,
            ip_address=s.ip_address,
            created_at=s.created_at.isoformat(),
            expires_at=s.expires_at.isoformat(),
            revoked=s.revoked_at is not None,
        )
        for s in sessions
    ]


@router.delete("/v1/me/sessions/{session_id}")
async def revoke_session(
    session_id: str,
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    await service.revoke_session(user_id=user.id, session_id=session_id)
    return {"revoked": True, "session_id": session_id}


@router.post("/v1/me/sessions/revoke-all")
async def revoke_all_sessions(
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> dict[str, object]:
    await service.revoke_all_sessions(user.id)
    return {"revoked_all": True}


# --- Per-engagement MFA requirement --------------------------------------------------------


@router.get("/v1/engagements/{engagement_id}/mfa-requirement")
async def get_mfa_requirement(
    engagement_id: str,
    _membership: object = Depends(require_engagement_member()),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> MfaRequirementResponse:
    return MfaRequirementResponse(
        engagement_id=engagement_id,
        mfa_required=await service.get_engagement_mfa_requirement(engagement_id),
    )


@router.put("/v1/engagements/{engagement_id}/mfa-requirement")
async def set_mfa_requirement(
    engagement_id: str,
    body: MfaRequirementRequest,
    membership: object = Depends(
        require_engagement_member(EngagementRole.COMPLIANCE_MANAGER, EngagementRole.CAE)
    ),
    user: User = Depends(get_current_db_user),
    service: AuthWaveService = Depends(get_auth_wave_service),
) -> MfaRequirementResponse:
    await service.set_engagement_mfa_requirement(
        engagement_id=engagement_id,
        mfa_required=body.mfa_required,
        actor_id=user.id,
    )
    return MfaRequirementResponse(engagement_id=engagement_id, mfa_required=body.mfa_required)
