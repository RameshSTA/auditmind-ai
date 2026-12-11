"""Request/response schemas for the auth wave (passkeys, TOTP MFA, sessions, SSO).

Kept separate from the domain entities they're built from — a request body is a wire-format
concern the domain layer never sees (same split as ``interface/schemas.py``).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class SessionResponse(BaseModel):
    """What a completed sign-in returns: the identity (for the BFF to mint its session) plus
    the refresh-token session that backs it. The refresh token is shown exactly once — the
    BFF stores it in an httpOnly cookie and never shows it to client JS."""

    subject: str
    display_name: str
    email: str
    engagement_id: str | None
    role: str | None
    refresh_token: str
    session_id: str


class MfaCompleteRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=64)
    code: str | None = Field(default=None, min_length=6, max_length=6)
    recovery_code: str | None = Field(default=None, min_length=1, max_length=32)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1, max_length=512)


class PasskeyRegistrationFinishRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=64)
    client_data_json: str = Field(..., min_length=1)
    attestation_object: str = Field(..., min_length=1)
    transports: list[str] = Field(default_factory=list)
    name: str = Field(default="Passkey", min_length=1, max_length=100)


class PasskeySummary(BaseModel):
    credential_id: str
    name: str
    transports: list[str]
    sign_count: int
    created_at: str | None
    last_used_at: str | None


class PasskeyLoginStartRequest(BaseModel):
    email: str | None = Field(default=None, max_length=254)


class PasskeyLoginFinishRequest(BaseModel):
    challenge_id: str = Field(..., min_length=1, max_length=64)
    credential_id: str = Field(..., min_length=1)
    client_data_json: str = Field(..., min_length=1)
    authenticator_data: str = Field(..., min_length=1)
    signature: str = Field(..., min_length=1)


class TotpEnrolmentResponse(BaseModel):
    """Returned once, at enrolment start: the secret and the provisioning URI. The secret is
    never returned again — the user scans it (or types it) now, then proves possession."""

    secret: str
    provisioning_uri: str


class TotpConfirmRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=6)


class TotpDisableRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=6)


class TotpForceReenrolRequest(BaseModel):
    """Forced TOTP re-enrolment (Wave D): only for when the old Fernet key is destroyed or
    lost and the stored secret can never be decrypted again. Requires the user's password
    (a stolen session alone must not strip MFA) and a non-empty audited reason."""

    password: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)


class TotpStatusResponse(BaseModel):
    enabled: bool
    enrolment_in_progress: bool
    recovery_codes_remaining: int
    # True when the stored secret is not yet encrypted under the current Fernet key — it
    # still works, and is re-encrypted automatically on the next successful verification.
    key_rotation_pending: bool = False


class RecoveryCodesResponse(BaseModel):
    """Plaintext recovery codes — shown exactly once, at generation. Only bcrypt hashes are
    stored server-side."""

    recovery_codes: list[str]


class RecoveryCodesRegenerateRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=6)


class SessionSummary(BaseModel):
    session_id: str
    device_label: str
    ip_address: str
    created_at: str
    expires_at: str
    revoked: bool
    current: bool = False


class SsoProviderStatus(BaseModel):
    provider: str
    configured: bool


class SsoStartResponse(BaseModel):
    authorization_url: str
    state: str
    challenge_id: str


class SsoCallbackRequest(BaseModel):
    code: str = Field(..., min_length=1)
    state: str = Field(..., min_length=1)
    challenge_id: str = Field(..., min_length=1, max_length=64)


class MfaRequirementRequest(BaseModel):
    mfa_required: bool


class MfaRequirementResponse(BaseModel):
    engagement_id: str
    mfa_required: bool
