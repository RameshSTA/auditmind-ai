"""Repository ports — interfaces the application layer depends on.

The infrastructure layer provides the only implementations of these protocols; the application
layer imports these ports, never a concrete SQLAlchemy repository, so the persistence technology
can change without touching application logic.
"""

from __future__ import annotations

from typing import Any, Protocol

from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    EngagementRosterEntry,
    EngagementSummary,
    User,
)


class UserRepository(Protocol):
    async def get_by_id(self, user_id: str) -> User | None: ...

    async def get_by_entra_object_id(self, entra_object_id: str) -> User | None: ...

    async def get_by_email(self, email: str) -> User | None: ...

    async def create(self, *, entra_object_id: str, display_name: str, email: str) -> User: ...


class CredentialRepository(Protocol):
    """Local email/password credentials — the self-service-signup counterpart to Entra JIT
    provisioning. Deliberately never exposes the hash itself past this port's return boundary in
    a form the application layer stores or logs; ``verify`` (on :class:`PasswordHasher`) is the
    only thing that ever compares against it."""

    async def create(self, *, user_id: str, password_hash: str) -> None: ...

    async def get_password_hash(self, user_id: str) -> str | None: ...


class PasswordHasher(Protocol):
    """A port so the application layer can be unit-tested against a fake hasher —
    the concrete algorithm (bcrypt) is an infrastructure decision, not a domain one."""

    def hash(self, password: str) -> str: ...

    def verify(self, password: str, password_hash: str) -> bool: ...


class RlsContextBinder(Protocol):
    """Binds the Row-Level Security session context for a *just-created* user, before that user
    has ever authenticated a request — the same ``set_rls_user_context`` call
    ``get_current_db_user`` makes on every request, injected as a port here so the application
    layer can call it without importing infrastructure/SQLAlchemy directly."""

    async def bind(self, *, user_id: str) -> None: ...


class EngagementMembershipRepository(Protocol):
    async def get_membership(
        self, *, user_id: str, engagement_id: str
    ) -> EngagementMembership | None: ...

    async def add_member(
        self, *, engagement_id: str, user_id: str, role: EngagementRole
    ) -> EngagementMembership:
        """Inserts a membership row. The only caller today is self-service signup granting a new
        user membership on themselves — safe under the ``engagement_members_self_insert`` RLS
        policy (migration ``d4a19e6b7f31``) only because the caller has already bound the RLS
        context to that same user id via :class:`RlsContextBinder` first; the database rejects
        any insert whose ``user_id`` doesn't match, regardless of what this method is passed."""
        ...

    async def list_for_current_user(self) -> list[EngagementMembership]:
        """Every membership row for the caller themselves — never a different user's, and
        deliberately takes no ``user_id`` parameter, so it is structurally impossible for a caller
        to (accidentally or otherwise) query on behalf of someone else. Scoped by the Row-Level
        Security context already bound on the session rather than a Python-supplied value,
        backstopped by (but, since the roster-visibility policy widened what RLS alone permits,
        no longer solely reliant on) RLS to narrow the result."""
        ...

    async def list_roster_for_engagement(self, engagement_id: str) -> list[EngagementRosterEntry]:
        """Every member of one engagement, joined with their user profile. Relies on the
        ``engagement_members_engagement_roster`` RLS policy (not an application-level filter) to
        make this safe: a caller who isn't themselves a member of ``engagement_id`` gets an empty
        result no matter what id is passed, because the database never returns rows for an
        engagement the RLS context isn't a member of."""
        ...

    async def remove_member(self, *, engagement_id: str, user_id: str) -> None:
        """Deletes one membership row. The only caller is an engagement admin
        (Compliance Manager / CAE) removing a member, or a member removing
        themselves — the ``engagement_members_admin_delete`` RLS policy
        (migration ``d3a70009de09``) enforces that at the database, whatever
        this method is passed."""
        ...

    async def list_for_current_user_with_engagement_names(self) -> list[EngagementSummary]:
        """Same scoping discipline as :meth:`list_for_current_user` (RLS-bound session context,
        no ``user_id`` parameter to get wrong) — joined with ``identity.engagements`` so the
        caller gets a real name to display instead of a bare id."""
        ...


class AuditTrailRecorder(Protocol):
    """The one thing this context needs from ``audit_trail`` — its own minimal
    protocol, same reasoning as every other context's: the bounded-context
    boundary applies between contexts, not just between layers. Membership
    changes are governance acts; they belong in the append-only trail."""

    async def record(
        self,
        *,
        engagement_id: str,
        actor_id: str,
        action: str,
        subject_type: str,
        subject_id: str,
        before_state: dict[str, Any] | None,
        after_state: dict[str, Any] | None,
    ) -> None: ...


# --- Auth wave (passkeys / TOTP MFA / sessions / SSO) -----------------------------------
# Same port discipline as above: the application service depends only on these protocols;
# Postgres implementations live in ``infrastructure/auth_repositories.py``.

from auditmind_api.identity.domain.auth_entities import (  # noqa: E402
    EngagementMfaRequirement,
    LoginEvent,
    RecoveryCode,
    SessionRecord,
    SsoIdentity,
    TotpEnrollment,
    WebAuthnCredential,
)


class ChallengeRecord:
    """A single-use server-side challenge (WebAuthn ceremony, MFA login step, OIDC state).

    The challenge bytes and any flow metadata (OIDC ``state``/``nonce``/``code_verifier``,
    the MFA challenge token's user) live server-side, keyed by an opaque id — the browser
    only ever presents the id back, never the secret itself."""

    def __init__(
        self,
        *,
        id: str,
        purpose: str,
        user_id: str | None,
        challenge: bytes,
        metadata: dict[str, Any],
        expires_at: Any,
    ) -> None:
        self.id = id
        self.purpose = purpose
        self.user_id = user_id
        self.challenge = challenge
        self.metadata = metadata
        self.expires_at = expires_at


class ChallengeStore(Protocol):
    async def create(
        self,
        *,
        purpose: str,
        user_id: str | None,
        challenge: bytes,
        metadata: dict[str, Any],
        expires_in_seconds: int,
    ) -> ChallengeRecord: ...

    async def consume(self, *, challenge_id: str, purpose: str) -> ChallengeRecord | None:
        """Returns and deletes the challenge (single-use). ``None`` when unknown, expired, or
        already consumed — the caller treats every ``None`` the same (fail the ceremony)."""
        ...


class WebAuthnCredentialRepository(Protocol):
    async def list_for_user(self, user_id: str) -> list[WebAuthnCredential]: ...

    async def get_by_credential_id(self, credential_id: str) -> WebAuthnCredential | None: ...

    async def create(
        self,
        *,
        user_id: str,
        credential_id: str,
        public_key_cose: str,
        sign_count: int,
        transports: tuple[str, ...],
        name: str,
    ) -> WebAuthnCredential: ...

    async def update_sign_count(self, *, credential_id: str, sign_count: int) -> None: ...

    async def delete(self, *, user_id: str, credential_id: str) -> bool: ...


class TotpRepository(Protocol):
    async def get(self, user_id: str) -> TotpEnrollment | None: ...

    async def create(
        self,
        *,
        user_id: str,
        encrypted_secret: str,
        encryption_key_id: str | None = None,
    ) -> TotpEnrollment: ...

    async def update_encrypted_secret(
        self,
        *,
        user_id: str,
        encrypted_secret: str,
        encryption_key_id: str | None,
    ) -> None:
        """Re-encrypts an existing enrolment under a new key (key rotation) without touching
        its verified state — the secret is the only thing that changes."""
        ...

    async def list_all(self) -> list[TotpEnrollment]:
        """Every enrolment, for the key-rotation maintenance command. The caller is the
        operator-owned maintenance process, never a per-user request."""
        ...

    async def mark_verified(self, user_id: str) -> None: ...

    async def delete(self, user_id: str) -> None: ...


class TotpSecretCipher(Protocol):
    @property
    def current_key_id(self) -> str | None:
        """The id encryption stamps — the newest key in the ring (``None`` on ciphers that
        predate versioned keys)."""
        ...

    def encrypt(self, secret: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


class RecoveryCodeRepository(Protocol):
    async def replace_all(self, *, user_id: str, code_hashes: list[str]) -> None:
        """Deletes any existing codes and stores the new hashed set (regeneration)."""
        ...

    async def list_unused(self, user_id: str) -> list[RecoveryCode]: ...

    async def mark_used(self, *, code_id: str) -> None: ...

    async def count_unused(self, user_id: str) -> int: ...


class SessionRepository(Protocol):
    async def create(
        self,
        *,
        user_id: str,
        family_id: str,
        refresh_token_hash: str,
        device_label: str,
        ip_address: str,
        user_agent: str,
        expires_at: Any,
        rotated_from_id: str | None,
    ) -> SessionRecord: ...

    async def get_by_token_hash(self, refresh_token_hash: str) -> SessionRecord | None: ...

    async def get_by_id(self, session_id: str) -> SessionRecord | None: ...

    async def list_for_user(self, user_id: str) -> list[SessionRecord]: ...

    async def revoke(self, session_id: str) -> None: ...

    async def revoke_family(self, family_id: str) -> None: ...

    async def revoke_all_for_user(self, user_id: str) -> None: ...


class LoginEventRecorder(Protocol):
    async def record(self, event: LoginEvent) -> None: ...


class SsoIdentityRepository(Protocol):
    async def get_by_provider(
        self, *, provider: str, provider_subject: str
    ) -> SsoIdentity | None: ...

    async def get_by_user(self, *, user_id: str, provider: str) -> SsoIdentity | None: ...

    async def create(
        self, *, user_id: str, provider: str, provider_subject: str, email: str
    ) -> SsoIdentity: ...


class EngagementMfaRepository(Protocol):
    async def get(self, engagement_id: str) -> EngagementMfaRequirement | None: ...

    async def set_required(
        self, *, engagement_id: str, mfa_required: bool, updated_by_user_id: str
    ) -> EngagementMfaRequirement: ...


class WebAuthnVerifier(Protocol):
    """Port for the WebAuthn ceremony — implemented by
    ``infrastructure/webauthn.py``'s :class:`CryptographyWebAuthnVerifier`, faked in tests with
    a verifier that checks a test authenticator's signatures."""

    def verify_registration(
        self,
        *,
        client_data_json: bytes,
        attestation_object: bytes,
        expected_challenge: bytes,
        rp_id: str,
        origin: str,
    ) -> Any: ...

    def verify_authentication(
        self,
        *,
        credential_public_key_cose: str,
        stored_sign_count: int,
        client_data_json: bytes,
        authenticator_data: bytes,
        signature: bytes,
        expected_challenge: bytes,
        rp_id: str,
        origin: str,
    ) -> int: ...


class OidcClientPort(Protocol):
    """The OIDC flow steps ``AuthWaveService`` needs — implemented by
    ``infrastructure/oidc.py``'s :class:`OidcClient`, faked in tests."""

    async def discover(self) -> dict[str, Any]: ...

    def build_authorization_request(self, *, authorization_endpoint: str) -> Any: ...

    async def exchange_code(
        self, *, token_endpoint: str, code: str, code_verifier: str
    ) -> dict[str, Any]: ...

    async def verify_id_token(
        self, *, id_token: str, jwks_uri: str, expected_nonce: str
    ) -> Any: ...
