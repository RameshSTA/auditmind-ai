#!/usr/bin/env python3
"""TOTP Fernet-key rotation maintenance command (Wave D).

The normal rotation path needs no command at all: add the new key to the ring, and every
secret is re-encrypted under it on its next successful verification. This command covers
the two cases that path cannot:

* ``list-stale`` — shows which enrolments are still encrypted under a retired key (or a
  pre-rotation bare token), so the operator knows when the old key can be dropped.
* ``re-encrypt-all`` — re-encrypts every stale enrolment under the current key now, instead
  of waiting for each user's next login. Enrolments that cannot be decrypted (the key that
  encrypted them is already gone from the ring) are reported, not deleted — they need the
  forced path below.
* ``force-reenrol-user`` — the forced path, for when the old key is destroyed or lost and a
  secret can never be decrypted again. Deletes the enrolment and all recovery codes for one
  user and records an audited ``mfa.totp.forced_reenrolment`` login event with the reason.
  The user must enrol a fresh authenticator app afterwards. This is the operator equivalent
  of ``POST /v1/auth/mfa/totp/force-reenrol`` (which a passkey-only account cannot use,
  because it has no password to present).

No RLS context is bound here: ``identity.totp_credentials`` and the login-event table carry
no RLS by design (migration ``f1a70001ce01``) — repository methods filter by the owning
``user_id`` instead — and this script runs as the operator, not as a user.

Usage:
  apps/api/.venv/bin/python scripts/rotate_totp_keys.py list-stale
  apps/api/.venv/bin/python scripts/rotate_totp_keys.py re-encrypt-all [--dry-run]
  apps/api/.venv/bin/python scripts/rotate_totp_keys.py force-reenrol-user \\
      --user-id <uuid> --reason "old key lost with decommissioned vault"

Environment: the usual AUDITMIND_* settings, with AUDITMIND_TOTP_ENCRYPTION_KEYS holding
the ring (newest first) — re-encryption uses its first entry as the current key. Without a
ring, the single AUDITMIND_TOTP_ENCRYPTION_KEY is the current key. Run ``alembic upgrade
head`` first: ``re-encrypt-all`` needs the ``encryption_key_id`` column (fd100001ce01).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "apps" / "api" / "src"))

from auditmind_api.identity.domain.auth_entities import LoginEvent
from auditmind_api.identity.infrastructure.auth_repositories import (
    PostgresLoginEventRecorder,
    PostgresRecoveryCodeRepository,
    PostgresTotpRepository,
)
from auditmind_api.identity.infrastructure.totp_cipher import (
    FernetTotpSecretCipher,
    parse_key_ring,
)
from auditmind_api.shared.database import get_session_factory
from auditmind_api.shared.settings import get_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TOTP Fernet-key rotation: list stale enrolments, re-encrypt them "
        "under the current key, or force one user to re-enrol."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "list-stale",
        help="List enrolments not encrypted under the current key.",
    )
    reencrypt = sub.add_parser(
        "re-encrypt-all",
        help="Re-encrypt every stale enrolment under the current key.",
    )
    reencrypt.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would change without writing anything.",
    )
    force = sub.add_parser(
        "force-reenrol-user",
        help="Delete one user's enrolment + recovery codes (old key lost). Audited.",
    )
    force.add_argument("--user-id", required=True, help="UUID of the user.")
    force.add_argument(
        "--reason",
        required=True,
        help="Why the old key cannot be recovered (recorded in the audit event).",
    )
    return parser


def _build_cipher() -> FernetTotpSecretCipher:
    settings = get_settings()
    if settings.totp_encryption_keys:
        return FernetTotpSecretCipher(
            key_ring=parse_key_ring(settings.totp_encryption_keys)
        )
    if settings.totp_encryption_key:
        return FernetTotpSecretCipher(settings.totp_encryption_key)
    print(
        "No TOTP encryption key is configured — set AUDITMIND_TOTP_ENCRYPTION_KEYS "
        "(or AUDITMIND_TOTP_ENCRYPTION_KEY).",
        file=sys.stderr,
    )
    raise SystemExit(2)


async def _list_stale(cipher: FernetTotpSecretCipher) -> int:
    factory = get_session_factory()
    async with factory() as session:
        repo = PostgresTotpRepository(session)
        enrolments = await repo.list_all()
    stale = [
        e for e in enrolments if e.encryption_key_id != cipher.current_key_id
    ]
    now = datetime.now(UTC).isoformat()
    print(f"{now} current key: {cipher.current_key_id} (ring: {', '.join(cipher.key_ids)})")
    print(f"{now} enrolments: {len(enrolments)}, stale: {len(stale)}")
    for enrolment in stale:
        print(
            f"{now} stale user_id={enrolment.user_id} "
            f"key_id={enrolment.encryption_key_id!r} verified={enrolment.verified}"
        )
    return 0


async def _reencrypt_all(cipher: FernetTotpSecretCipher, *, dry_run: bool) -> int:
    factory = get_session_factory()
    async with factory() as session:
        repo = PostgresTotpRepository(session)
        enrolments = await repo.list_all()
        now = datetime.now(UTC).isoformat()
        changed = skipped = failed = 0
        for enrolment in enrolments:
            if enrolment.encryption_key_id == cipher.current_key_id:
                skipped += 1
                continue
            try:
                secret = cipher.decrypt(enrolment.encrypted_secret)
            except Exception:
                failed += 1
                print(
                    f"{now} FAILED user_id={enrolment.user_id} "
                    f"key_id={enrolment.encryption_key_id!r}: secret cannot be "
                    "decrypted with any key in the ring — needs forced re-enrolment."
                )
                continue
            if dry_run:
                print(
                    f"{now} would re-encrypt user_id={enrolment.user_id} "
                    f"key_id={enrolment.encryption_key_id!r} -> {cipher.current_key_id}"
                )
            else:
                await repo.update_encrypted_secret(
                    user_id=enrolment.user_id,
                    encrypted_secret=cipher.encrypt(secret),
                    encryption_key_id=cipher.current_key_id,
                )
                print(
                    f"{now} re-encrypted user_id={enrolment.user_id} "
                    f"key_id={enrolment.encryption_key_id!r} -> {cipher.current_key_id}"
                )
            changed += 1
        if not dry_run:
            await session.commit()
    print(
        f"{now} {'dry run: ' if dry_run else ''}changed={changed} "
        f"already-current={skipped} failed={failed}"
    )
    return 1 if failed else 0


async def _force_reenrol_user(*, user_id: str, reason: str) -> int:
    _build_cipher()  # Validates the key config before touching data.
    factory = get_session_factory()
    async with factory() as session:
        repo = PostgresTotpRepository(session)
        codes = PostgresRecoveryCodeRepository(session)
        events = PostgresLoginEventRecorder(session)
        enrolment = await repo.get(user_id)
        if enrolment is None:
            print(f"No TOTP enrolment exists for user {user_id} — nothing to do.")
            return 0
        await repo.delete(user_id)
        await codes.replace_all(user_id=user_id, code_hashes=[])
        await events.record(
            LoginEvent(
                id=str(uuid.uuid4()),
                user_id=user_id,
                event_type="mfa.totp.forced_reenrolment",
                ip_address="",
                user_agent="rotate_totp_keys.py",
                device_label="operator",
                suspicious=False,
                detail={
                    "reason": reason,
                    "had_verified_enrolment": enrolment.verified,
                    "operator": "rotate_totp_keys.py force-reenrol-user",
                },
            )
        )
        await session.commit()
    now = datetime.now(UTC).isoformat()
    print(
        f"{now} forced re-enrolment for user_id={user_id} (verified={enrolment.verified}): "
        "enrolment and recovery codes deleted, audited as mfa.totp.forced_reenrolment. "
        "The user must enrol a fresh authenticator app."
    )
    return 0


async def _main(args: argparse.Namespace) -> int:
    if args.command == "force-reenrol-user":
        return await _force_reenrol_user(user_id=args.user_id, reason=args.reason)
    cipher = _build_cipher()
    if args.command == "list-stale":
        return await _list_stale(cipher)
    if args.command == "re-encrypt-all":
        return await _reencrypt_all(cipher, dry_run=args.dry_run)
    raise AssertionError(f"unknown command {args.command!r}")  # argparse prevents this


def main() -> int:
    return asyncio.run(_main(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
