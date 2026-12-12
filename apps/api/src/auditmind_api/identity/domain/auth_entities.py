"""Domain entities for the auth wave (passkeys, TOTP MFA, sessions, SSO).

Plain, framework-free dataclasses — this module imports nothing from SQLAlchemy, FastAPI, or any
other infrastructure concern, the same rule ``domain/entities.py`` follows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class WebAuthnCredential:
    """One registered passkey (a WebAuthn credential) belonging to a user.

    ``credential_id`` and ``public_key_cose`` are stored base64url-encoded (no padding) so they
    survive JSON and Postgres ``text`` columns unchanged; the raw bytes are recovered with
    :func:`auditmind_api.identity.infrastructure.webauthn.b64url_decode` at verification time.
    ``public_key_cose`` is the COSE_Key bytes from the attestation object, not a PEM — the
    verifier parses it back into a ``cryptography`` public key on every authentication.
    """

    id: str
    user_id: str
    credential_id: str
    public_key_cose: str
    sign_count: int
    transports: tuple[str, ...] = ()
    name: str = "Passkey"
    created_at: datetime | None = None
    last_used_at: datetime | None = None


@dataclass(frozen=True)
class TotpEnrollment:
    """A user's TOTP (authenticator-app) enrolment. The secret itself is never stored here in
    the clear — the repository stores the Fernet-encrypted blob and this entity carries that
    ciphertext; only the cipher (infrastructure) can turn it back into the base32 secret.
    ``encryption_key_id`` is the Fernet key id the secret is encrypted under (``None`` for
    rows written before Wave D key rotation, which carry a bare Fernet token) — it is how the
    service knows whether a secret needs re-encrypting under the current key."""

    user_id: str
    encrypted_secret: str
    verified: bool
    created_at: datetime | None = None
    verified_at: datetime | None = None
    encryption_key_id: str | None = None


@dataclass(frozen=True)
class RecoveryCode:
    """One single-use MFA recovery code. Only the bcrypt hash is ever persisted; the plaintext
    code is shown to the user exactly once, at generation time."""

    id: str
    user_id: str
    code_hash: str
    used_at: datetime | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class SessionRecord:
    """One refresh-token session (one device/browser). ``refresh_token_hash`` is the SHA-256 of
    the opaque token the client holds — the token itself is never stored. ``family_id`` groups
    every rotation of one login together so a reused (already-rotated) token revokes the whole
    family. ``revoked_at`` set means the session is dead; ``rotated_from_id`` links a session
    to the one it replaced."""

    id: str
    user_id: str
    family_id: str
    refresh_token_hash: str
    device_label: str
    ip_address: str
    user_agent: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None = None
    rotated_from_id: str | None = None
    revoked_at: datetime | None = None


@dataclass(frozen=True)
class LoginEvent:
    """One row of the auth audit trail: every login attempt (success or failure), MFA challenge,
    passkey use, SSO callback, session rotation/revocation, and suspicious-login signal. This is
    the auth trail — unlike ``audit_trail.events`` it needs no engagement id, because a login
    happens before any engagement is in scope."""

    id: str
    user_id: str | None
    event_type: str
    ip_address: str
    user_agent: str
    device_label: str
    suspicious: bool
    detail: dict[str, object] = field(default_factory=dict)
    created_at: datetime | None = None


@dataclass(frozen=True)
class SsoIdentity:
    """A linked external identity: one Google/Microsoft account bound to one local user, keyed
    by the provider's stable subject (``sub``) so a changed email at the provider cannot hijack
    or orphan the link."""

    id: str
    user_id: str
    provider: str
    provider_subject: str
    email: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class EngagementMfaRequirement:
    """Whether an engagement requires MFA for its members. Absent row == not required."""

    engagement_id: str
    mfa_required: bool
    updated_by_user_id: str | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class ProviderConfig:
    """One SSO provider's registration, from environment (never from code). ``configured`` is
    False when any required value is missing — the router answers ``configured: false`` and
    refuses to start the flow."""

    provider: str
    client_id: str
    client_secret: str
    redirect_uri: str
    tenant: str = ""  # Microsoft only; ignored for Google.

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    @property
    def issuer(self) -> str:
        if self.provider == "google":
            return "https://accounts.google.com"
        return f"https://login.microsoftonline.com/{self.tenant or 'common'}/v2.0"

    @property
    def discovery_url(self) -> str:
        return f"{self.issuer}/.well-known/openid-configuration"


@dataclass(frozen=True)
class AuthorizationRequest:
    authorization_url: str
    state: str
    nonce: str
    code_verifier: str


@dataclass(frozen=True)
class VerifiedIdentity:
    """What a verified ID token proves: the provider's stable subject, email, and display name.
    The service links this to a local user by ``provider_subject`` first, email second (for a
    first-time link to an existing local account with the same verified email)."""

    provider: str
    provider_subject: str
    email: str
    display_name: str


#: The SSO providers this codebase implements. Anything else is rejected at the service
#: boundary — adding a provider means a new ``ProviderConfig`` + discovery issuer, never a
#: stringly-typed branch somewhere in a router.
SUPPORTED_PROVIDERS: tuple[str, ...] = ("google", "microsoft")
