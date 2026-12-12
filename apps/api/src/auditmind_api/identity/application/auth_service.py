"""Application service for the auth wave: passkeys, TOTP MFA, sessions, and SSO.

Orchestrates domain entities through ports — no SQL, no HTTP, no framework import here, the
same rule ``application/services.py`` follows. The WebAuthn ceremony itself lives behind the
``WebAuthnVerifier`` port; TOTP maths is pure domain (``domain/totp.py``); OIDC HTTP lives
behind the ``OidcClientPort``.

Security notes the caller (router/BFF) must preserve:
- A passkey login with user verification counts as a phishing-resistant second factor, so it
  satisfies an engagement MFA requirement on its own.
- A password login that needs MFA returns *no* session — only a single-use MFA challenge id.
  The session is issued by ``complete_mfa_login`` after the second factor verifies.
- Refresh-token reuse (presenting an already-rotated token) revokes the whole token family:
  that pattern is what a stolen refresh token looks like.
- A "suspicious login" is a *signal*, never a block: a first login from a new device/IP is
  recorded in ``identity.login_events`` with ``suspicious=true`` and the login still succeeds.
  Blocking on it would lock out every legitimate first login from a new laptop.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from auditmind_api.identity.domain.auth_entities import (
    SUPPORTED_PROVIDERS,
    LoginEvent,
    ProviderConfig,
    SessionRecord,
    VerifiedIdentity,
    WebAuthnCredential,
)
from auditmind_api.identity.domain.encoding import b64url_decode, b64url_encode
from auditmind_api.identity.domain.entities import EngagementRole, User
from auditmind_api.identity.domain.ports import (
    AuditTrailRecorder,
    ChallengeStore,
    CredentialRepository,
    EngagementMembershipRepository,
    EngagementMfaRepository,
    LoginEventRecorder,
    OidcClientPort,
    PasswordHasher,
    RecoveryCodeRepository,
    RlsContextBinder,
    SessionRepository,
    SsoIdentityRepository,
    TotpRepository,
    TotpSecretCipher,
    UserRepository,
    WebAuthnCredentialRepository,
    WebAuthnVerifier,
)
from auditmind_api.identity.domain.totp import (
    generate_recovery_codes,
    generate_secret,
    normalize_recovery_code,
    provisioning_uri,
    verify_code,
)
from auditmind_api.shared.errors import AuthenticationError, ValidationError

# Challenge lifetimes: WebAuthn ceremonies and the MFA login step are interactive (a human is
# mid-flow), SSO round-trips through a browser redirect. Ten minutes covers all three without
# leaving a usable challenge lying around for long.
CHALLENGE_TTL_SECONDS = 600
MFA_LOGIN_CHALLENGE_TTL_SECONDS = 600
# Recovery codes a fresh enrolment (or a regeneration) issues.
RECOVERY_CODE_COUNT = 10


@dataclass(frozen=True)
class TotpStatus:
    enabled: bool
    enrolment_in_progress: bool
    recovery_codes_remaining: int
    # True when the stored secret is not encrypted under the cipher's current key (a rotation
    # is pending for this user). The secret still works — the old key is still in the ring —
    # and it is re-encrypted automatically on the next successful verification.
    key_rotation_pending: bool = False


@dataclass(frozen=True)
class SsoStartOutcome:
    """What ``start_sso`` returns: the URL to redirect the browser to, plus the server-side
    challenge id the BFF keeps in a short-lived cookie and presents back at the callback."""

    authorization_url: str
    state: str
    challenge_id: str


@dataclass(frozen=True)
class PasswordLoginOutcome:
    user: User
    mfa_required: bool
    challenge_id: str | None = None
    session: SessionRecord | None = None
    refresh_token: str | None = None


@dataclass(frozen=True)
class SessionOutcome:
    user: User
    session: SessionRecord
    refresh_token: str


@dataclass(frozen=True)
class TotpEnrolmentStart:
    secret: str
    provisioning_uri: str


def _hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _device_label(user_agent: str, ip_address: str) -> str:
    """A human-readable device label from what the request actually carried — never trusted
    for an auth decision, only shown in the session list so a user recognises their own
    devices."""
    agent = (user_agent or "").strip()
    if not agent:
        return f"Unknown device ({ip_address})"
    return agent[:120]


class AuthWaveService:
    def __init__(
        self,
        *,
        user_repository: UserRepository,
        membership_repository: EngagementMembershipRepository,
        credential_repository: CredentialRepository,
        password_hasher: PasswordHasher,
        passkey_repository: WebAuthnCredentialRepository,
        totp_repository: TotpRepository,
        recovery_code_repository: RecoveryCodeRepository,
        session_repository: SessionRepository,
        sso_repository: SsoIdentityRepository,
        engagement_mfa_repository: EngagementMfaRepository,
        challenge_store: ChallengeStore,
        webauthn_verifier: WebAuthnVerifier,
        provider_configs: dict[str, ProviderConfig],
        oidc_client_factory: Callable[[ProviderConfig], OidcClientPort],
        rp_id: str,
        rp_name: str,
        origin: str,
        refresh_token_ttl_days: int = 30,
        default_engagement_id: str | None = None,
        totp_cipher: TotpSecretCipher | None = None,
        rls_context_binder: RlsContextBinder | None = None,
        login_event_recorder: LoginEventRecorder | None = None,
        audit_recorder: AuditTrailRecorder | None = None,
    ) -> None:
        self._users = user_repository
        self._memberships = membership_repository
        self._credentials = credential_repository
        self._hasher = password_hasher
        self._passkeys = passkey_repository
        self._totp = totp_repository
        self._recovery_codes = recovery_code_repository
        self._sessions = session_repository
        self._sso = sso_repository
        self._engagement_mfa = engagement_mfa_repository
        self._challenges = challenge_store
        self._webauthn = webauthn_verifier
        self._provider_configs = provider_configs
        self._oidc_client_factory = oidc_client_factory
        self._rp_id = rp_id
        self._rp_name = rp_name
        self._origin = origin
        self._refresh_ttl = timedelta(days=refresh_token_ttl_days)
        self._default_engagement_id = default_engagement_id
        self._totp_cipher = totp_cipher
        self._rls_binder = rls_context_binder
        self._login_events = login_event_recorder
        self._audit = audit_recorder

    # --- shared helpers ------------------------------------------------------------

    async def _record_login_event(
        self,
        *,
        user_id: str | None,
        event_type: str,
        ip_address: str,
        user_agent: str,
        device_label: str,
        suspicious: bool = False,
        detail: dict[str, object] | None = None,
    ) -> None:
        if self._login_events is None:
            return
        await self._login_events.record(
            LoginEvent(
                id=str(uuid.uuid4()),
                user_id=user_id,
                event_type=event_type,
                ip_address=ip_address,
                user_agent=user_agent,
                device_label=device_label,
                suspicious=suspicious,
                detail=detail or {},
            )
        )

    async def _is_new_device_or_ip(
        self, *, user_id: str, device_label: str, ip_address: str
    ) -> bool:
        sessions = await self._sessions.list_for_user(user_id)
        return not any(
            s.device_label == device_label and s.ip_address == ip_address and s.revoked_at is None
            for s in sessions
        )

    async def _issue_session(
        self,
        *,
        user: User,
        ip_address: str,
        user_agent: str,
        device_label: str,
        event_type: str,
    ) -> SessionOutcome:
        suspicious = await self._is_new_device_or_ip(
            user_id=user.id, device_label=device_label, ip_address=ip_address
        )
        token = secrets.token_urlsafe(48)
        now = datetime.now(UTC)
        session = await self._sessions.create(
            user_id=user.id,
            family_id=str(uuid.uuid4()),
            refresh_token_hash=_hash_refresh_token(token),
            device_label=device_label,
            ip_address=ip_address,
            user_agent=user_agent,
            expires_at=now + self._refresh_ttl,
            rotated_from_id=None,
        )
        await self._record_login_event(
            user_id=user.id,
            event_type=event_type,
            ip_address=ip_address,
            user_agent=user_agent,
            device_label=device_label,
            suspicious=suspicious,
            detail={"session_id": session.id, "family_id": session.family_id},
        )
        return SessionOutcome(user=user, session=session, refresh_token=token)

    async def _authenticate_password(self, *, email: str, password: str) -> User:
        """Same generic error whether the email is unknown or the password is wrong — never
        revealing which (mirrors ``IdentityService.authenticate``)."""
        normalized_email = email.strip().lower()
        user = await self._users.get_by_email(normalized_email)
        if user is None:
            raise AuthenticationError("Invalid email or password.")
        password_hash = await self._credentials.get_password_hash(user.id)
        if password_hash is None or not self._hasher.verify(password, password_hash):
            raise AuthenticationError("Invalid email or password.")
        return user

    async def _mfa_needed(self, user: User) -> bool:
        enrolment = await self._totp.get(user.id)
        if enrolment is not None and enrolment.verified:
            return True
        if self._default_engagement_id:
            membership = await self._memberships.get_membership(
                user_id=user.id, engagement_id=self._default_engagement_id
            )
            if membership is not None:
                requirement = await self._engagement_mfa.get(self._default_engagement_id)
                if requirement is not None and requirement.mfa_required:
                    return True
        return False

    async def _require_totp_cipher(self) -> TotpSecretCipher:
        if self._totp_cipher is None:
            raise ValidationError(
                "TOTP enrolment is not configured for this deployment — "
                "set AUDITMIND_TOTP_ENCRYPTION_KEY first."
            )
        return self._totp_cipher

    # --- password login + MFA step ---------------------------------------------------

    async def login_with_password(
        self,
        *,
        email: str,
        password: str,
        ip_address: str,
        user_agent: str,
    ) -> PasswordLoginOutcome:
        user = await self._authenticate_password(email=email, password=password)
        # Bind the RLS context before anything else reads a policy-protected
        # table: _mfa_needed looks up identity.engagement_members, whose
        # SELECT policies evaluate current_setting('app.current_user_id',
        # true)::uuid. With no context bound the setting is an empty string
        # and the cast raises InvalidTextRepresentationError — a live login
        # 500 (trace 04d986b7dc2850e012dfc5c6042280b9, 9 Dec 2026) that broke
        # ALL password logins. Even if the cast did not raise, the
        # membership row would be invisible and MFA would be wrongly skipped
        # for an engagement that requires it. The login route also binds the
        # context after this returns; same user, so that is harmless.
        if self._rls_binder is not None:
            await self._rls_binder.bind(user_id=user.id)
        label = _device_label(user_agent, ip_address)
        if await self._mfa_needed(user):
            challenge = await self._challenges.create(
                purpose="mfa-login",
                user_id=user.id,
                challenge=secrets.token_bytes(32),
                metadata={},
                expires_in_seconds=MFA_LOGIN_CHALLENGE_TTL_SECONDS,
            )
            await self._record_login_event(
                user_id=user.id,
                event_type="login.password.mfa_required",
                ip_address=ip_address,
                user_agent=user_agent,
                device_label=label,
            )
            return PasswordLoginOutcome(user=user, mfa_required=True, challenge_id=challenge.id)
        outcome = await self._issue_session(
            user=user,
            ip_address=ip_address,
            user_agent=user_agent,
            device_label=label,
            event_type="login.password.success",
        )
        return PasswordLoginOutcome(
            user=user,
            mfa_required=False,
            session=outcome.session,
            refresh_token=outcome.refresh_token,
        )

    async def complete_mfa_login(
        self,
        *,
        challenge_id: str,
        code: str | None = None,
        recovery_code: str | None = None,
        ip_address: str,
        user_agent: str,
    ) -> SessionOutcome:
        challenge = await self._challenges.consume(challenge_id=challenge_id, purpose="mfa-login")
        if challenge is None or challenge.user_id is None:
            raise AuthenticationError("This sign-in step has expired. Sign in again.")
        user_id = challenge.user_id
        label = _device_label(user_agent, ip_address)
        verified = False
        method = "totp"
        if code is not None:
            verified = await self._verify_totp_code(user_id=user_id, code=code)
        elif recovery_code is not None:
            verified = await self._use_recovery_code(user_id=user_id, code=recovery_code)
            method = "recovery_code"
        if not verified:
            await self._record_login_event(
                user_id=user_id,
                event_type="login.mfa.failed",
                ip_address=ip_address,
                user_agent=user_agent,
                device_label=label,
                detail={"method": method},
            )
            raise AuthenticationError("The second-factor code is not valid.")
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise AuthenticationError("This sign-in step has expired. Sign in again.")
        return await self._issue_session(
            user=user,
            ip_address=ip_address,
            user_agent=user_agent,
            device_label=label,
            event_type="login.mfa.success",
        )

    # --- passkeys --------------------------------------------------------------------

    async def start_passkey_registration(self, user: User) -> dict[str, Any]:
        challenge = await self._challenges.create(
            purpose="webauthn-registration",
            user_id=user.id,
            challenge=secrets.token_bytes(32),
            metadata={},
            expires_in_seconds=CHALLENGE_TTL_SECONDS,
        )
        existing = await self._passkeys.list_for_user(user.id)
        # The attestation level the deployment's trust policy asks for: "direct" when a
        # trusted root is required (the client must send a full statement), else "none".
        # Fakes in tests have no such attribute, so default to "none" there.
        attestation = getattr(self._webauthn, "attestation_preference", "none")
        return {
            "challenge_id": challenge.id,
            "options": {
                "rp": {"name": self._rp_name, "id": self._rp_id},
                "user": {
                    "id": b64url_encode(user.id.encode("utf-8")),
                    "name": user.email,
                    "displayName": user.display_name,
                },
                "challenge": b64url_encode(challenge.challenge),
                "pubKeyCredParams": [
                    {"type": "public-key", "alg": -7},
                    {"type": "public-key", "alg": -257},
                    {"type": "public-key", "alg": -8},
                ],
                "timeout": 60000,
                "attestation": attestation,
                "authenticatorSelection": {
                    "residentKey": "preferred",
                    "userVerification": "preferred",
                },
                "excludeCredentials": [
                    {"type": "public-key", "id": c.credential_id} for c in existing
                ],
            },
        }

    async def finish_passkey_registration(
        self,
        *,
        user_id: str,
        challenge_id: str,
        client_data_json: str,
        attestation_object: str,
        transports: tuple[str, ...] = (),
        name: str = "Passkey",
    ) -> WebAuthnCredential:
        challenge = await self._challenges.consume(
            challenge_id=challenge_id, purpose="webauthn-registration"
        )
        if challenge is None or challenge.user_id != user_id:
            raise AuthenticationError("This passkey registration has expired. Start again.")
        result = self._webauthn.verify_registration(
            client_data_json=b64url_decode(client_data_json),
            attestation_object=b64url_decode(attestation_object),
            expected_challenge=challenge.challenge,
            rp_id=self._rp_id,
            origin=self._origin,
        )
        existing = await self._passkeys.get_by_credential_id(result.credential_id)
        if existing is not None:
            raise ValidationError("This passkey is already registered.")
        credential = await self._passkeys.create(
            user_id=user_id,
            credential_id=result.credential_id,
            public_key_cose=result.public_key_cose,
            sign_count=result.sign_count,
            transports=transports,
            name=name.strip() or "Passkey",
        )
        await self._record_login_event(
            user_id=user_id,
            event_type="passkey.registered",
            ip_address="",
            user_agent="",
            device_label="",
            detail={
                "credential_id": result.credential_id,
                "attestation_fmt": result.attestation_fmt,
                "attestation_trusted": result.attestation_trusted,
            },
        )
        return credential

    async def list_passkeys(self, user_id: str) -> list[WebAuthnCredential]:
        return await self._passkeys.list_for_user(user_id)

    async def delete_passkey(self, *, user_id: str, credential_id: str) -> None:
        credential = await self._passkeys.get_by_credential_id(credential_id)
        if credential is None or credential.user_id != user_id:
            raise ValidationError("No such passkey.")
        remaining = [
            c
            for c in await self._passkeys.list_for_user(user_id)
            if c.credential_id != credential_id
        ]
        has_password = (await self._credentials.get_password_hash(user_id)) is not None
        enrolment = await self._totp.get(user_id)
        has_totp = enrolment is not None and enrolment.verified
        if not remaining and not has_password and not has_totp:
            raise ValidationError(
                "This is your only sign-in method. Register another passkey or set a "
                "password first — deleting it would lock you out."
            )
        await self._passkeys.delete(user_id=user_id, credential_id=credential_id)

    async def start_passkey_login(self, email: str | None = None) -> dict[str, Any]:
        user = None
        allow_credentials: list[dict[str, Any]] = []
        if email:
            user = await self._users.get_by_email(email.strip().lower())
            if user is not None:
                allow_credentials = [
                    {
                        "type": "public-key",
                        "id": c.credential_id,
                        "transports": list(c.transports),
                    }
                    for c in await self._passkeys.list_for_user(user.id)
                ]
        challenge = await self._challenges.create(
            purpose="webauthn-authentication",
            user_id=user.id if user else None,
            challenge=secrets.token_bytes(32),
            metadata={},
            expires_in_seconds=CHALLENGE_TTL_SECONDS,
        )
        return {
            "challenge_id": challenge.id,
            "options": {
                "challenge": b64url_encode(challenge.challenge),
                "timeout": 60000,
                "rpId": self._rp_id,
                "allowCredentials": allow_credentials,
                "userVerification": "preferred",
            },
        }

    async def finish_passkey_login(
        self,
        *,
        challenge_id: str,
        credential_id: str,
        client_data_json: str,
        authenticator_data: str,
        signature: str,
        ip_address: str,
        user_agent: str,
    ) -> SessionOutcome:
        challenge = await self._challenges.consume(
            challenge_id=challenge_id, purpose="webauthn-authentication"
        )
        if challenge is None:
            raise AuthenticationError("This passkey sign-in has expired. Start again.")
        credential = await self._passkeys.get_by_credential_id(credential_id)
        if credential is None:
            raise AuthenticationError("Unknown passkey.")
        if challenge.user_id is not None and challenge.user_id != credential.user_id:
            raise AuthenticationError("Passkey does not belong to this sign-in.")
        label = _device_label(user_agent, ip_address)
        new_sign_count = self._webauthn.verify_authentication(
            credential_public_key_cose=credential.public_key_cose,
            stored_sign_count=credential.sign_count,
            client_data_json=b64url_decode(client_data_json),
            authenticator_data=b64url_decode(authenticator_data),
            signature=b64url_decode(signature),
            expected_challenge=challenge.challenge,
            rp_id=self._rp_id,
            origin=self._origin,
        )
        await self._passkeys.update_sign_count(
            credential_id=credential_id, sign_count=new_sign_count
        )
        user = await self._users.get_by_id(credential.user_id)
        if user is None:
            raise AuthenticationError("Unknown passkey.")
        # A passkey ceremony with user verification is a phishing-resistant second factor, so
        # it satisfies an engagement MFA requirement on its own — no extra TOTP step.
        return await self._issue_session(
            user=user,
            ip_address=ip_address,
            user_agent=user_agent,
            device_label=label,
            event_type="login.passkey.success",
        )

    # --- TOTP MFA ----------------------------------------------------------------------

    async def start_totp_enrolment(self, user: User) -> TotpEnrolmentStart:
        cipher = await self._require_totp_cipher()
        existing = await self._totp.get(user.id)
        if existing is not None and existing.verified:
            raise ValidationError(
                "Authenticator-app sign-in is already enabled. Disable it first to re-enrol."
            )
        secret = generate_secret()
        await self._totp.create(
            user_id=user.id,
            encrypted_secret=cipher.encrypt(secret),
            encryption_key_id=getattr(cipher, "current_key_id", None),
        )
        return TotpEnrolmentStart(
            secret=secret,
            provisioning_uri=provisioning_uri(secret=secret, account_name=user.email),
        )

    async def _maybe_reencrypt_totp(
        self,
        *,
        user_id: str,
        enrolment: Any,
        cipher: TotpSecretCipher,
        secret: str,
    ) -> None:
        """Opportunistic re-encryption after a successful verification: when the stored secret
        is encrypted under a retired key (or a pre-rotation bare token), re-encrypt it under
        the current key so the old key can eventually be retired. Failures here must never
        fail the login that just verified — the next successful verification retries."""
        current_key_id = getattr(cipher, "current_key_id", None)
        if current_key_id is None or enrolment.encryption_key_id == current_key_id:
            return
        try:
            await self._totp.update_encrypted_secret(
                user_id=user_id,
                encrypted_secret=cipher.encrypt(secret),
                encryption_key_id=current_key_id,
            )
        except Exception:
            return

    async def _verify_totp_code(self, *, user_id: str, code: str) -> bool:
        cipher = await self._require_totp_cipher()
        enrolment = await self._totp.get(user_id)
        if enrolment is None or not enrolment.verified:
            return False
        try:
            secret = cipher.decrypt(enrolment.encrypted_secret)
        except ValidationError:
            return False
        if not verify_code(secret, code):
            return False
        await self._maybe_reencrypt_totp(
            user_id=user_id, enrolment=enrolment, cipher=cipher, secret=secret
        )
        return True

    async def confirm_totp_enrolment(self, *, user_id: str, code: str) -> list[str]:
        cipher = await self._require_totp_cipher()
        enrolment = await self._totp.get(user_id)
        if enrolment is None:
            raise ValidationError("No authenticator enrolment is in progress.")
        if enrolment.verified:
            raise ValidationError("Authenticator-app sign-in is already enabled.")
        secret = cipher.decrypt(enrolment.encrypted_secret)
        if not verify_code(secret, code):
            raise AuthenticationError("The code is not valid. Check your authenticator app.")
        # The enrolment was created under whatever key was current at enrolment start; a
        # rotation since then leaves it stale — re-encrypt now that possession is proven.
        await self._maybe_reencrypt_totp(
            user_id=user_id, enrolment=enrolment, cipher=cipher, secret=secret
        )
        await self._totp.mark_verified(user_id)
        codes = generate_recovery_codes(count=RECOVERY_CODE_COUNT)
        await self._recovery_codes.replace_all(
            user_id=user_id,
            code_hashes=[self._hasher.hash(normalize_recovery_code(c)) for c in codes],
        )
        await self._record_login_event(
            user_id=user_id,
            event_type="mfa.totp.enabled",
            ip_address="",
            user_agent="",
            device_label="",
        )
        return codes

    async def totp_status(self, user_id: str) -> TotpStatus:
        enrolment = await self._totp.get(user_id)
        current_key_id = (
            getattr(self._totp_cipher, "current_key_id", None)
            if self._totp_cipher is not None
            else None
        )
        return TotpStatus(
            enabled=enrolment is not None and enrolment.verified,
            enrolment_in_progress=enrolment is not None and not enrolment.verified,
            recovery_codes_remaining=await self._recovery_codes.count_unused(user_id),
            key_rotation_pending=bool(
                enrolment is not None
                and current_key_id is not None
                and enrolment.encryption_key_id != current_key_id
            ),
        )

    async def force_totp_reenrolment(self, *, user_id: str, password: str, reason: str) -> None:
        """Forced re-enrolment — the escape hatch for when rotation is *forced* because the old
        Fernet key is destroyed or lost, so the stored secret can never be decrypted again.

        This is deliberately explicit and destructive: it deletes the enrolment and every
        recovery code, and the user must enrol a fresh authenticator app afterwards. It never
        runs silently — a non-empty reason is required and the reset is recorded as a
        ``mfa.totp.forced_reenrolment`` login event — and it never runs on a stolen session
        alone: the user's password must be presented. Accounts with no password (passkey-only)
        cannot use this self-service path; the operator runs the maintenance command
        (``scripts/rotate_totp_keys.py force-reenrol-user``) for them instead.
        """
        reason = (reason or "").strip()
        if not reason:
            raise ValidationError(
                "A reason is required — forced re-enrolment is audited, so say why the "
                "old key cannot be recovered."
            )
        enrolment = await self._totp.get(user_id)
        if enrolment is None:
            raise ValidationError("No authenticator enrolment exists for this user.")
        password_hash = await self._credentials.get_password_hash(user_id)
        if password_hash is None:
            raise ValidationError(
                "This account has no password, so the password check cannot run. Ask an "
                "engagement admin to run the operator command "
                "(scripts/rotate_totp_keys.py force-reenrol-user) instead."
            )
        if not self._hasher.verify(password, password_hash):
            raise AuthenticationError("Invalid password.")
        await self._totp.delete(user_id)
        await self._recovery_codes.replace_all(user_id=user_id, code_hashes=[])
        await self._record_login_event(
            user_id=user_id,
            event_type="mfa.totp.forced_reenrolment",
            ip_address="",
            user_agent="",
            device_label="",
            detail={"reason": reason, "had_verified_enrolment": enrolment.verified},
        )

    async def disable_totp(self, *, user_id: str, code: str) -> None:
        if not await self._verify_totp_code(user_id=user_id, code=code):
            raise AuthenticationError("The code is not valid.")
        await self._totp.delete(user_id)
        await self._recovery_codes.replace_all(user_id=user_id, code_hashes=[])
        await self._record_login_event(
            user_id=user_id,
            event_type="mfa.totp.disabled",
            ip_address="",
            user_agent="",
            device_label="",
        )

    async def regenerate_recovery_codes(self, *, user_id: str, code: str) -> list[str]:
        if not await self._verify_totp_code(user_id=user_id, code=code):
            raise AuthenticationError("The code is not valid.")
        codes = generate_recovery_codes(count=RECOVERY_CODE_COUNT)
        await self._recovery_codes.replace_all(
            user_id=user_id,
            code_hashes=[self._hasher.hash(normalize_recovery_code(c)) for c in codes],
        )
        return codes

    async def _use_recovery_code(self, *, user_id: str, code: str) -> bool:
        normalized = normalize_recovery_code(code)
        for candidate in await self._recovery_codes.list_unused(user_id):
            if self._hasher.verify(normalized, candidate.code_hash):
                await self._recovery_codes.mark_used(code_id=candidate.id)
                return True
        return False

    # --- sessions ------------------------------------------------------------------------

    async def refresh_session(
        self,
        *,
        refresh_token: str,
        ip_address: str,
        user_agent: str,
    ) -> SessionOutcome:
        token_hash = _hash_refresh_token(refresh_token)
        record = await self._sessions.get_by_token_hash(token_hash)
        if record is None:
            raise AuthenticationError("Session is not valid. Sign in again.")
        label = _device_label(user_agent, ip_address)
        if record.revoked_at is not None:
            # Reuse detection: this token was already rotated (a newer session in the same
            # family points back at it) — a stolen refresh token being replayed. Revoke the
            # whole family and fail, rather than handing out a fresh session.
            family = await self._sessions.list_for_user(record.user_id)
            rotated = any(s.rotated_from_id == record.id for s in family)
            if rotated:
                await self._sessions.revoke_family(record.family_id)
                await self._record_login_event(
                    user_id=record.user_id,
                    event_type="session.refresh_token_reused",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    device_label=label,
                    suspicious=True,
                    detail={"family_id": record.family_id},
                )
            raise AuthenticationError("Session is not valid. Sign in again.")
        if record.expires_at <= datetime.now(UTC):
            await self._sessions.revoke(record.id)
            raise AuthenticationError("Session has expired. Sign in again.")
        user = await self._users.get_by_id(record.user_id)
        if user is None:
            raise AuthenticationError("Session is not valid. Sign in again.")
        new_token = secrets.token_urlsafe(48)
        now = datetime.now(UTC)
        new_session = await self._sessions.create(
            user_id=record.user_id,
            family_id=record.family_id,
            refresh_token_hash=_hash_refresh_token(new_token),
            device_label=label,
            ip_address=ip_address,
            user_agent=user_agent,
            expires_at=now + self._refresh_ttl,
            rotated_from_id=record.id,
        )
        await self._sessions.revoke(record.id)
        await self._record_login_event(
            user_id=record.user_id,
            event_type="session.refreshed",
            ip_address=ip_address,
            user_agent=user_agent,
            device_label=label,
            detail={"session_id": new_session.id, "family_id": record.family_id},
        )
        return SessionOutcome(user=user, session=new_session, refresh_token=new_token)

    async def list_sessions(self, user_id: str) -> list[SessionRecord]:
        return await self._sessions.list_for_user(user_id)

    async def revoke_session(self, *, user_id: str, session_id: str) -> None:
        record = await self._sessions.get_by_id(session_id)
        if record is None or record.user_id != user_id:
            raise ValidationError("No such session.")
        await self._sessions.revoke(session_id)

    async def revoke_all_sessions(self, user_id: str) -> None:
        await self._sessions.revoke_all_for_user(user_id)

    # --- SSO -----------------------------------------------------------------------------

    def list_sso_providers(self) -> list[dict[str, object]]:
        return [
            {"provider": provider, "configured": config.configured}
            for provider, config in sorted(self._provider_configs.items())
        ]

    async def start_sso(self, provider: str) -> SsoStartOutcome:
        if provider not in SUPPORTED_PROVIDERS:
            raise ValidationError(f"Unknown sign-in provider: {provider!r}.")
        config = self._provider_configs.get(provider)
        if config is None or not config.configured:
            raise ValidationError(f"{provider} sign-in is not configured for this deployment.")
        client = self._oidc_client_factory(config)
        discovery = await client.discover()
        authorization_endpoint = discovery.get("authorization_endpoint")
        token_endpoint = discovery.get("token_endpoint")
        jwks_uri = discovery.get("jwks_uri")
        if not (
            isinstance(authorization_endpoint, str)
            and isinstance(token_endpoint, str)
            and isinstance(jwks_uri, str)
        ):
            raise AuthenticationError("Identity provider discovery is missing required endpoints.")
        request = client.build_authorization_request(authorization_endpoint=authorization_endpoint)
        challenge = await self._challenges.create(
            purpose="oidc",
            user_id=None,
            challenge=secrets.token_bytes(32),
            metadata={
                "provider": provider,
                "state": request.state,
                "nonce": request.nonce,
                "code_verifier": request.code_verifier,
                "token_endpoint": token_endpoint,
                "jwks_uri": jwks_uri,
            },
            expires_in_seconds=CHALLENGE_TTL_SECONDS,
        )
        # The challenge row's id is the server-side key for this flow; the BFF keeps it in a
        # short-lived cookie and presents it back at the callback alongside `code`/`state`.
        # ``request.state`` itself is in the authorization URL the browser carries.
        return SsoStartOutcome(
            authorization_url=request.authorization_url,
            state=request.state,
            challenge_id=challenge.id,
        )

    async def finish_sso(
        self,
        *,
        provider: str,
        code: str,
        state: str,
        challenge_id: str,
        ip_address: str,
        user_agent: str,
    ) -> SessionOutcome:
        if provider not in SUPPORTED_PROVIDERS:
            raise ValidationError(f"Unknown sign-in provider: {provider!r}.")
        config = self._provider_configs.get(provider)
        if config is None or not config.configured:
            raise ValidationError(f"{provider} sign-in is not configured for this deployment.")
        challenge = await self._challenges.consume(challenge_id=challenge_id, purpose="oidc")
        if challenge is None:
            raise AuthenticationError("This sign-in has expired. Start again.")
        metadata = challenge.metadata
        if metadata.get("provider") != provider or metadata.get("state") != state:
            raise AuthenticationError("Sign-in state does not match. Start again.")
        token_endpoint = metadata.get("token_endpoint")
        jwks_uri = metadata.get("jwks_uri")
        nonce = metadata.get("nonce")
        code_verifier = metadata.get("code_verifier")
        if not (
            isinstance(token_endpoint, str)
            and isinstance(jwks_uri, str)
            and isinstance(nonce, str)
            and isinstance(code_verifier, str)
        ):
            raise AuthenticationError("This sign-in has expired. Start again.")
        client = self._oidc_client_factory(config)
        token_data = await client.exchange_code(
            token_endpoint=token_endpoint, code=code, code_verifier=code_verifier
        )
        id_token = token_data.get("id_token")
        if not isinstance(id_token, str):
            raise AuthenticationError("Identity provider did not return an ID token.")
        verified: VerifiedIdentity = await client.verify_id_token(
            id_token=id_token, jwks_uri=jwks_uri, expected_nonce=nonce
        )
        user = await self._resolve_sso_user(verified)
        label = _device_label(user_agent, ip_address)
        return await self._issue_session(
            user=user,
            ip_address=ip_address,
            user_agent=user_agent,
            device_label=label,
            event_type=f"login.sso.{provider}.success",
        )

    async def _resolve_sso_user(self, verified: VerifiedIdentity) -> User:
        linked = await self._sso.get_by_provider(
            provider=verified.provider, provider_subject=verified.provider_subject
        )
        if linked is not None:
            user = await self._users.get_by_id(linked.user_id)
            if user is not None:
                return user
        existing = await self._users.get_by_email(verified.email)
        if existing is not None:
            await self._sso.create(
                user_id=existing.id,
                provider=verified.provider,
                provider_subject=verified.provider_subject,
                email=verified.email,
            )
            return existing
        user = await self._users.create(
            entra_object_id=f"sso:{verified.provider}:{verified.provider_subject}",
            display_name=verified.display_name,
            email=verified.email,
        )
        await self._sso.create(
            user_id=user.id,
            provider=verified.provider,
            provider_subject=verified.provider_subject,
            email=verified.email,
        )
        if self._default_engagement_id:
            if self._rls_binder is not None:
                await self._rls_binder.bind(user_id=user.id)
            await self._memberships.add_member(
                engagement_id=self._default_engagement_id,
                user_id=user.id,
                role=EngagementRole.AUDITOR,
            )
        return user

    # --- per-engagement MFA requirement ----------------------------------------------------

    async def get_engagement_mfa_requirement(self, engagement_id: str) -> bool:
        requirement = await self._engagement_mfa.get(engagement_id)
        return requirement.mfa_required if requirement is not None else False

    async def set_engagement_mfa_requirement(
        self, *, engagement_id: str, mfa_required: bool, actor_id: str
    ) -> None:
        before = await self._engagement_mfa.get(engagement_id)
        await self._engagement_mfa.set_required(
            engagement_id=engagement_id, mfa_required=mfa_required, updated_by_user_id=actor_id
        )
        if self._audit is not None:
            await self._audit.record(
                engagement_id=engagement_id,
                actor_id=actor_id,
                action="identity.mfa_requirement_changed",
                subject_type="engagement",
                subject_id=engagement_id,
                before_state={"mfa_required": before.mfa_required if before is not None else False},
                after_state={"mfa_required": mfa_required},
            )
