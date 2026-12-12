"""Postgres-backed implementations of the auth-wave repository ports.

Same discipline as ``infrastructure/repository.py``: every query here runs under whatever RLS
user context the caller has already bound. The auth tables are user-scoped by construction —
each repository method takes the owning ``user_id`` and filters on it, so a caller can never
list or revoke another user's passkeys/sessions by passing a different id (the router's
``get_current_db_user`` is the only source of that id).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.identity.domain.auth_entities import (
    EngagementMfaRequirement,
    LoginEvent,
    RecoveryCode,
    SessionRecord,
    SsoIdentity,
    TotpEnrollment,
    WebAuthnCredential,
)
from auditmind_api.identity.domain.encoding import b64url_decode, b64url_encode
from auditmind_api.identity.domain.ports import ChallengeRecord
from auditmind_api.identity.infrastructure.models import (
    AuthChallengeModel,
    EngagementMfaRequirementModel,
    LoginEventModel,
    RecoveryCodeModel,
    SessionModel,
    SsoIdentityModel,
    TotpCredentialModel,
    WebAuthnCredentialModel,
)


def _to_passkey(model: WebAuthnCredentialModel) -> WebAuthnCredential:
    return WebAuthnCredential(
        id=str(model.id),
        user_id=str(model.user_id),
        credential_id=model.credential_id,
        public_key_cose=model.public_key_cose,
        sign_count=model.sign_count,
        transports=tuple(t for t in model.transports.split(",") if t),
        name=model.name,
        created_at=model.created_at,
        last_used_at=model.last_used_at,
    )


def _to_session(model: SessionModel) -> SessionRecord:
    return SessionRecord(
        id=str(model.id),
        user_id=str(model.user_id),
        family_id=str(model.family_id),
        refresh_token_hash=model.refresh_token_hash,
        device_label=model.device_label,
        ip_address=model.ip_address,
        user_agent=model.user_agent,
        created_at=model.created_at,
        expires_at=model.expires_at,
        last_used_at=model.last_used_at,
        rotated_from_id=str(model.rotated_from_id) if model.rotated_from_id else None,
        revoked_at=model.revoked_at,
    )


class PostgresChallengeStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        purpose: str,
        user_id: str | None,
        challenge: bytes,
        metadata: dict[str, Any],
        expires_in_seconds: int,
    ) -> ChallengeRecord:
        model = AuthChallengeModel(
            purpose=purpose,
            user_id=uuid.UUID(user_id) if user_id else None,
            challenge_b64=b64url_encode(challenge),
            metadata_json=json.dumps(metadata),
            expires_at=datetime.now(UTC) + timedelta(seconds=expires_in_seconds),
        )
        self._session.add(model)
        await self._session.flush()
        return ChallengeRecord(
            id=str(model.id),
            purpose=purpose,
            user_id=user_id,
            challenge=challenge,
            metadata=metadata,
            expires_at=model.expires_at,
        )

    async def consume(self, *, challenge_id: str, purpose: str) -> ChallengeRecord | None:
        try:
            challenge_uuid = uuid.UUID(challenge_id)
        except (ValueError, AttributeError, TypeError):
            return None
        result = await self._session.execute(
            select(AuthChallengeModel).where(AuthChallengeModel.id == challenge_uuid)
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        await self._session.delete(model)
        await self._session.flush()
        if model.purpose != purpose:
            return None
        if model.expires_at <= datetime.now(UTC):
            return None
        metadata = json.loads(model.metadata_json) if model.metadata_json else {}
        if not isinstance(metadata, dict):
            return None
        return ChallengeRecord(
            id=str(model.id),
            purpose=model.purpose,
            user_id=str(model.user_id) if model.user_id else None,
            challenge=b64url_decode(model.challenge_b64),
            metadata=metadata,
            expires_at=model.expires_at,
        )


class PostgresWebAuthnCredentialRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: str) -> list[WebAuthnCredential]:
        result = await self._session.execute(
            select(WebAuthnCredentialModel)
            .where(WebAuthnCredentialModel.user_id == user_id)
            .order_by(WebAuthnCredentialModel.created_at)
        )
        return [_to_passkey(m) for m in result.scalars().all()]

    async def get_by_credential_id(self, credential_id: str) -> WebAuthnCredential | None:
        result = await self._session.execute(
            select(WebAuthnCredentialModel).where(
                WebAuthnCredentialModel.credential_id == credential_id
            )
        )
        model = result.scalar_one_or_none()
        return _to_passkey(model) if model else None

    async def create(
        self,
        *,
        user_id: str,
        credential_id: str,
        public_key_cose: str,
        sign_count: int,
        transports: tuple[str, ...],
        name: str,
    ) -> WebAuthnCredential:
        model = WebAuthnCredentialModel(
            user_id=user_id,
            credential_id=credential_id,
            public_key_cose=public_key_cose,
            sign_count=sign_count,
            transports=",".join(transports),
            name=name,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_passkey(model)

    async def update_sign_count(self, *, credential_id: str, sign_count: int) -> None:
        result = await self._session.execute(
            select(WebAuthnCredentialModel).where(
                WebAuthnCredentialModel.credential_id == credential_id
            )
        )
        model = result.scalar_one_or_none()
        if model is not None:
            model.sign_count = sign_count
            model.last_used_at = datetime.now(UTC)
            await self._session.flush()

    async def delete(self, *, user_id: str, credential_id: str) -> bool:
        existing = await self.get_by_credential_id(credential_id)
        if existing is None or existing.user_id != user_id:
            return False
        await self._session.execute(
            delete(WebAuthnCredentialModel).where(
                WebAuthnCredentialModel.user_id == user_id,
                WebAuthnCredentialModel.credential_id == credential_id,
            )
        )
        await self._session.flush()
        return True


class PostgresTotpRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: str) -> TotpEnrollment | None:
        result = await self._session.execute(
            select(TotpCredentialModel).where(TotpCredentialModel.user_id == user_id)
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        return TotpEnrollment(
            user_id=str(model.user_id),
            encrypted_secret=model.encrypted_secret,
            verified=model.verified,
            created_at=model.created_at,
            verified_at=model.verified_at,
            encryption_key_id=model.encryption_key_id,
        )

    async def create(
        self,
        *,
        user_id: str,
        encrypted_secret: str,
        encryption_key_id: str | None = None,
    ) -> TotpEnrollment:
        result = await self._session.execute(
            select(TotpCredentialModel).where(TotpCredentialModel.user_id == user_id)
        )
        model = result.scalar_one_or_none()
        if model is not None:
            # Re-enrolment overwrites the unverified secret; a verified enrolment is replaced
            # only after the service has required the user to disable it first.
            model.encrypted_secret = encrypted_secret
            model.encryption_key_id = encryption_key_id
            model.verified = False
            model.verified_at = None
        else:
            model = TotpCredentialModel(
                user_id=user_id,
                encrypted_secret=encrypted_secret,
                encryption_key_id=encryption_key_id,
                verified=False,
            )
            self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return TotpEnrollment(
            user_id=str(model.user_id),
            encrypted_secret=model.encrypted_secret,
            verified=model.verified,
            created_at=model.created_at,
            verified_at=model.verified_at,
            encryption_key_id=model.encryption_key_id,
        )

    async def update_encrypted_secret(
        self,
        *,
        user_id: str,
        encrypted_secret: str,
        encryption_key_id: str | None,
    ) -> None:
        result = await self._session.execute(
            select(TotpCredentialModel).where(TotpCredentialModel.user_id == user_id)
        )
        model = result.scalar_one_or_none()
        if model is not None:
            model.encrypted_secret = encrypted_secret
            model.encryption_key_id = encryption_key_id
            await self._session.flush()

    async def list_all(self) -> list[TotpEnrollment]:
        result = await self._session.execute(select(TotpCredentialModel))
        return [
            TotpEnrollment(
                user_id=str(model.user_id),
                encrypted_secret=model.encrypted_secret,
                verified=model.verified,
                created_at=model.created_at,
                verified_at=model.verified_at,
                encryption_key_id=model.encryption_key_id,
            )
            for model in result.scalars().all()
        ]

    async def mark_verified(self, user_id: str) -> None:
        result = await self._session.execute(
            select(TotpCredentialModel).where(TotpCredentialModel.user_id == user_id)
        )
        model = result.scalar_one_or_none()
        if model is not None:
            model.verified = True
            model.verified_at = datetime.now(UTC)
            await self._session.flush()

    async def delete(self, user_id: str) -> None:
        await self._session.execute(
            delete(TotpCredentialModel).where(TotpCredentialModel.user_id == user_id)
        )
        await self._session.flush()


class PostgresRecoveryCodeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def replace_all(self, *, user_id: str, code_hashes: list[str]) -> None:
        await self._session.execute(
            delete(RecoveryCodeModel).where(RecoveryCodeModel.user_id == user_id)
        )
        for code_hash in code_hashes:
            self._session.add(RecoveryCodeModel(user_id=user_id, code_hash=code_hash))
        await self._session.flush()

    async def list_unused(self, user_id: str) -> list[RecoveryCode]:
        result = await self._session.execute(
            select(RecoveryCodeModel).where(
                RecoveryCodeModel.user_id == user_id,
                RecoveryCodeModel.used_at.is_(None),
            )
        )
        return [
            RecoveryCode(
                id=str(m.id),
                user_id=str(m.user_id),
                code_hash=m.code_hash,
                used_at=m.used_at,
                created_at=m.created_at,
            )
            for m in result.scalars().all()
        ]

    async def mark_used(self, *, code_id: str) -> None:
        result = await self._session.execute(
            select(RecoveryCodeModel).where(RecoveryCodeModel.id == code_id)
        )
        model = result.scalar_one_or_none()
        if model is not None:
            model.used_at = datetime.now(UTC)
            await self._session.flush()

    async def count_unused(self, user_id: str) -> int:
        return len(await self.list_unused(user_id))


class PostgresSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        user_id: str,
        family_id: str,
        refresh_token_hash: str,
        device_label: str,
        ip_address: str,
        user_agent: str,
        expires_at: datetime,
        rotated_from_id: str | None,
    ) -> SessionRecord:
        model = SessionModel(
            user_id=user_id,
            family_id=family_id,
            refresh_token_hash=refresh_token_hash,
            device_label=device_label,
            ip_address=ip_address,
            user_agent=user_agent,
            expires_at=expires_at,
            rotated_from_id=uuid.UUID(rotated_from_id) if rotated_from_id else None,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return _to_session(model)

    async def get_by_token_hash(self, refresh_token_hash: str) -> SessionRecord | None:
        result = await self._session.execute(
            select(SessionModel).where(SessionModel.refresh_token_hash == refresh_token_hash)
        )
        model = result.scalar_one_or_none()
        return _to_session(model) if model else None

    async def get_by_id(self, session_id: str) -> SessionRecord | None:
        try:
            session_uuid = uuid.UUID(session_id)
        except (ValueError, AttributeError, TypeError):
            return None
        result = await self._session.execute(
            select(SessionModel).where(SessionModel.id == session_uuid)
        )
        model = result.scalar_one_or_none()
        return _to_session(model) if model else None

    async def list_for_user(self, user_id: str) -> list[SessionRecord]:
        result = await self._session.execute(
            select(SessionModel)
            .where(SessionModel.user_id == user_id)
            .order_by(SessionModel.created_at.desc())
        )
        return [_to_session(m) for m in result.scalars().all()]

    async def revoke(self, session_id: str) -> None:
        record = await self.get_by_id(session_id)
        if record is None:
            return
        result = await self._session.execute(
            select(SessionModel).where(SessionModel.id == uuid.UUID(session_id))
        )
        model = result.scalar_one_or_none()
        if model is not None and model.revoked_at is None:
            model.revoked_at = datetime.now(UTC)
            await self._session.flush()

    async def revoke_family(self, family_id: str) -> None:
        result = await self._session.execute(
            select(SessionModel).where(
                SessionModel.family_id == family_id,
                SessionModel.revoked_at.is_(None),
            )
        )
        for model in result.scalars().all():
            model.revoked_at = datetime.now(UTC)
        await self._session.flush()

    async def revoke_all_for_user(self, user_id: str) -> None:
        result = await self._session.execute(
            select(SessionModel).where(
                SessionModel.user_id == user_id,
                SessionModel.revoked_at.is_(None),
            )
        )
        for model in result.scalars().all():
            model.revoked_at = datetime.now(UTC)
        await self._session.flush()


class PostgresLoginEventRecorder:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, event: LoginEvent) -> None:
        self._session.add(
            LoginEventModel(
                id=uuid.UUID(event.id),
                user_id=uuid.UUID(event.user_id) if event.user_id else None,
                event_type=event.event_type,
                ip_address=event.ip_address,
                user_agent=event.user_agent,
                device_label=event.device_label,
                suspicious=event.suspicious,
                detail_json=json.dumps(event.detail),
            )
        )
        await self._session.flush()


class PostgresSsoIdentityRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_provider(self, *, provider: str, provider_subject: str) -> SsoIdentity | None:
        result = await self._session.execute(
            select(SsoIdentityModel).where(
                SsoIdentityModel.provider == provider,
                SsoIdentityModel.provider_subject == provider_subject,
            )
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        return SsoIdentity(
            id=str(model.id),
            user_id=str(model.user_id),
            provider=model.provider,
            provider_subject=model.provider_subject,
            email=model.email,
            created_at=model.created_at,
        )

    async def get_by_user(self, *, user_id: str, provider: str) -> SsoIdentity | None:
        result = await self._session.execute(
            select(SsoIdentityModel).where(
                SsoIdentityModel.user_id == user_id,
                SsoIdentityModel.provider == provider,
            )
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        return SsoIdentity(
            id=str(model.id),
            user_id=str(model.user_id),
            provider=model.provider,
            provider_subject=model.provider_subject,
            email=model.email,
            created_at=model.created_at,
        )

    async def create(
        self, *, user_id: str, provider: str, provider_subject: str, email: str
    ) -> SsoIdentity:
        model = SsoIdentityModel(
            user_id=user_id,
            provider=provider,
            provider_subject=provider_subject,
            email=email,
        )
        self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return SsoIdentity(
            id=str(model.id),
            user_id=str(model.user_id),
            provider=model.provider,
            provider_subject=model.provider_subject,
            email=model.email,
            created_at=model.created_at,
        )


class PostgresEngagementMfaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, engagement_id: str) -> EngagementMfaRequirement | None:
        result = await self._session.execute(
            select(EngagementMfaRequirementModel).where(
                EngagementMfaRequirementModel.engagement_id == engagement_id
            )
        )
        model = result.scalar_one_or_none()
        if model is None:
            return None
        return EngagementMfaRequirement(
            engagement_id=str(model.engagement_id),
            mfa_required=model.mfa_required,
            updated_by_user_id=str(model.updated_by_user_id) if model.updated_by_user_id else None,
            updated_at=model.updated_at,
        )

    async def set_required(
        self, *, engagement_id: str, mfa_required: bool, updated_by_user_id: str
    ) -> EngagementMfaRequirement:
        result = await self._session.execute(
            select(EngagementMfaRequirementModel).where(
                EngagementMfaRequirementModel.engagement_id == engagement_id
            )
        )
        model = result.scalar_one_or_none()
        if model is not None:
            model.mfa_required = mfa_required
            model.updated_by_user_id = uuid.UUID(updated_by_user_id)
        else:
            model = EngagementMfaRequirementModel(
                engagement_id=engagement_id,
                mfa_required=mfa_required,
                updated_by_user_id=uuid.UUID(updated_by_user_id),
            )
            self._session.add(model)
        await self._session.flush()
        await self._session.refresh(model)
        return EngagementMfaRequirement(
            engagement_id=str(model.engagement_id),
            mfa_required=model.mfa_required,
            updated_by_user_id=str(model.updated_by_user_id) if model.updated_by_user_id else None,
            updated_at=model.updated_at,
        )
