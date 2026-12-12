"""SQLAlchemy ORM models for the ``identity`` Postgres schema.

This is the only module in the identity context allowed to know about SQLAlchemy. Domain entities
(plain dataclasses in ``domain.entities``) are mapped to/from these models at the repository
boundary and are never used interchangeably with them — the same "persistence model is not a
domain entity" separation already applied to API request/response schemas, applied here to the
ORM layer instead.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from auditmind_api.shared.orm_base import Base


class UserModel(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entra_object_id: Mapped[str] = mapped_column(String, unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TenantModel(Base):
    __tablename__ = "tenants"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EngagementModel(Base):
    __tablename__ = "engagements"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.tenants.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String, nullable=False)
    business_unit: Mapped[str] = mapped_column(String, nullable=False, default="")
    sensitivity_tier: Mapped[str] = mapped_column(String, nullable=False, default="internal")
    status: Mapped[str] = mapped_column(String, nullable=False, default="planning")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CredentialModel(Base):
    """Local email/password credentials for self-service signup. One row per user,
    enforced by ``user_id`` being both primary key and a unique FK — a second ``create`` call for
    the same user is a programming error, not a supported "update password" path (unbuilt)."""

    __tablename__ = "credentials"
    __table_args__ = {"schema": "identity"}

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), primary_key=True
    )
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EngagementMembershipModel(Base):
    """Row-Level Security is enabled on this table by the Alembic migration, not here — SQLAlchemy
    models describe shape, not policy, and the RLS policy itself lives in the migration."""

    __tablename__ = "engagement_members"
    __table_args__ = {"schema": "identity"}

    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.engagements.id"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String, nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuthChallengeModel(Base):
    """Single-use server-side challenges (WebAuthn ceremonies, MFA login step, OIDC state).

    The challenge bytes are stored base64url-encoded; ``metadata_json`` holds flow data (OIDC
    state/nonce/code_verifier/endpoints). A row is deleted when consumed — an expired or
    already-consumed challenge fails the ceremony that presents it."""

    __tablename__ = "auth_challenges"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=True
    )
    challenge_b64: Mapped[str] = mapped_column(String, nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebAuthnCredentialModel(Base):
    """One registered passkey. ``public_key_cose`` is the base64url COSE_Key bytes from the
    attestation object; ``sign_count`` is the authenticator's counter at last use (clone
    detection compares against it on every authentication)."""

    __tablename__ = "webauthn_credentials"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    credential_id: Mapped[str] = mapped_column(String, unique=True, nullable=False, index=True)
    public_key_cose: Mapped[str] = mapped_column(String, nullable=False)
    sign_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    transports: Mapped[str] = mapped_column(String, nullable=False, default="")
    name: Mapped[str] = mapped_column(String, nullable=False, default="Passkey")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TotpCredentialModel(Base):
    """A user's TOTP enrolment. ``encrypted_secret`` is the Fernet-encrypted base32 secret —
    never a plaintext secret. ``verified`` is False until the user proves possession with a
    code from their authenticator app (enrolment is a two-step flow, not a silent enable)."""

    __tablename__ = "totp_credentials"
    __table_args__ = {"schema": "identity"}

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), primary_key=True
    )
    encrypted_secret: Mapped[str] = mapped_column(String, nullable=False)
    # Fernet key id the secret is encrypted under (Wave D rotation) — NULL for rows written
    # before rotation, which carry a bare Fernet token. No RLS on this table (see migration
    # f1a70001ce01); enforcement stays in the repository layer.
    encryption_key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RecoveryCodeModel(Base):
    """One single-use MFA recovery code — only the bcrypt hash is stored. ``used_at`` set means
    the code is spent; unused codes are the only ones a recovery-code login attempt checks."""

    __tablename__ = "mfa_recovery_codes"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[str] = mapped_column(String, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SessionModel(Base):
    """One refresh-token session (one device/browser). Only the SHA-256 hash of the opaque
    refresh token is stored — the token itself is never persisted. ``family_id`` groups every
    rotation of one login so reuse detection can revoke the whole family."""

    __tablename__ = "sessions"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    refresh_token_hash: Mapped[str] = mapped_column(String, unique=True, nullable=False, index=True)
    device_label: Mapped[str] = mapped_column(String, nullable=False, default="")
    ip_address: Mapped[str] = mapped_column(String, nullable=False, default="")
    user_agent: Mapped[str] = mapped_column(String, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rotated_from_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginEventModel(Base):
    """The auth audit trail: login attempts, MFA challenges, passkey use, SSO callbacks, session
    rotation/revocation, and suspicious-login signals. Unlike ``audit_trail.events`` this needs
    no engagement id — a login happens before any engagement is in scope."""

    __tablename__ = "login_events"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    ip_address: Mapped[str] = mapped_column(String, nullable=False, default="")
    user_agent: Mapped[str] = mapped_column(String, nullable=False, default="")
    device_label: Mapped[str] = mapped_column(String, nullable=False, default="")
    suspicious: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SsoIdentityModel(Base):
    """A linked external identity: one Google/Microsoft account bound to one local user. The
    (provider, provider_subject) pair is unique — the provider's stable subject is the link
    key, never the (changeable) email."""

    __tablename__ = "sso_identities"
    __table_args__ = {"schema": "identity"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("identity.users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    provider_subject: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EngagementMfaRequirementModel(Base):
    """Whether an engagement requires MFA for its members. Absent row == not required."""

    __tablename__ = "engagement_mfa_requirements"
    __table_args__ = {"schema": "identity"}

    engagement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("identity.engagements.id", ondelete="CASCADE"),
        primary_key=True,
    )
    mfa_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
