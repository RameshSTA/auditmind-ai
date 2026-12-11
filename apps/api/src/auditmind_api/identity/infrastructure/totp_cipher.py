"""Fernet encryption for TOTP secrets at rest, with versioned-key rotation.

A TOTP secret must be recoverable (the server recomputes the code on every login), so hashing
is not an option — it is encrypted with a Fernet key that lives outside the database
(``AUDITMIND_TOTP_ENCRYPTION_KEY``, or the Key Vault secret of the same purpose). The cipher is
a port-adjacent infrastructure adapter: the application layer only ever asks it to encrypt or
decrypt, and the service refuses to enrol TOTP at all when no cipher is wired — a secret must
never be stored in the clear because a key was forgotten.

Key rotation (Wave D): a deployment outgrows a single key — the key leaks, an operator leaves,
or policy demands periodic rotation — and every stored secret must survive the change. The
cipher therefore holds a *ring* of keys, newest first:

* Encryption always uses the first (current) key, and stamps its id on the ciphertext:
  ``v1.<key-id>.<fernet-token>``. The key id is stored alongside each encrypted secret (in
  the ``totp_credentials.encryption_key_id`` column as well as in the ciphertext itself), so
  the deployment always knows which key a row needs.
* Decryption tries keys newest → oldest (the stamped key first when it is present), so a
  secret encrypted under a retired key still verifies after rotation — the user is never
  locked out by a rotation.
* A secret encrypted under an old key is re-encrypted under the current key on its next
  successful verification (see ``AuthWaveService._maybe_reencrypt_totp``), or in bulk by the
  maintenance command (``scripts/rotate_totp_keys.py``). Once every row is on the current
  key, the old key is dropped from the ring — that is the retirement step.
* Ciphertexts written before Wave D carry no ``v1.<key-id>.`` prefix (a bare Fernet token).
  They still decrypt: the ring is tried newest → oldest. The first successful verification
  re-encrypts them in the versioned form.

Configuration (see ``shared/settings.py``): ``AUDITMIND_TOTP_ENCRYPTION_KEYS`` is the ring,
comma-separated ``key-id:base64-fernet-key`` entries, newest first — e.g.
``k202612:<key>,k202501:<key>``. When it is set it takes precedence over the single-key
``AUDITMIND_TOTP_ENCRYPTION_KEY`` (which stays as the fallback for deployments that have not
rotated yet; a single key becomes a one-entry ring with id ``"k1"``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken

from auditmind_api.shared.errors import ValidationError

__all__ = ["FernetTotpSecretCipher", "parse_key_ring"]

_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CIPHERTEXT_RE = re.compile(r"^v1\.([A-Za-z0-9][A-Za-z0-9_-]{0,63})\.(.+)$", re.DOTALL)

_GENERATE_HINT = (
    "Generate one with: python -c "
    '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
)


@dataclass(frozen=True)
class _RingKey:
    key_id: str
    fernet: Fernet


def parse_key_ring(spec: str) -> list[tuple[str, str]]:
    """Parses a ring spec — ``key-id:base64-fernet-key`` entries separated by commas, newest
    first — into ``(key_id, key)`` pairs. Raises :class:`ValidationError` on any malformed
    entry, duplicate id, or invalid Fernet key; a bad ring must fail loudly at startup, not
    silently leave TOTP unusable."""
    if not spec.strip():
        raise ValidationError("TOTP key ring is empty.")
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_entry in spec.split(","):
        entry = raw_entry.strip()
        if not entry:
            raise ValidationError(
                "TOTP key ring has an empty entry — use 'key-id:fernet-key' entries "
                "separated by commas."
            )
        if ":" not in entry:
            raise ValidationError(
                f"TOTP key ring entry {entry!r} is malformed — expected " "'key-id:fernet-key'."
            )
        key_id, key = entry.split(":", 1)
        key_id = key_id.strip()
        key = key.strip()
        if not _KEY_ID_RE.match(key_id):
            raise ValidationError(
                f"TOTP key id {key_id!r} is invalid — use letters, digits, '-' or '_', "
                "starting with a letter or digit."
            )
        if key_id in seen:
            raise ValidationError(
                f"TOTP key ring repeats key id {key_id!r} — each rotation needs a new id."
            )
        seen.add(key_id)
        try:
            Fernet(key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise ValidationError(
                f"TOTP key ring entry {key_id!r} is not a valid Fernet key. " f"{_GENERATE_HINT}"
            ) from exc
        entries.append((key_id, key))
    return entries


class FernetTotpSecretCipher:
    """Encrypts/decrypts TOTP secrets with a versioned ring of Fernet keys.

    Construct with a single key (``FernetTotpSecretCipher(key)`` — the historical form, one
    entry with id ``"k1"``) or a ring (``FernetTotpSecretCipher(key_ring=[(id, key), ...])``,
    newest first). Either way ``current_key_id`` is the id encryption stamps, and
    ``decrypt`` tries every key newest → oldest.
    """

    def __init__(
        self, key: str | None = None, *, key_ring: list[tuple[str, str]] | None = None
    ) -> None:
        if key_ring is not None:
            if not key_ring:
                raise ValidationError(
                    "TOTP enrolment needs at least one Fernet key — the secret must "
                    "never be stored unencrypted."
                )
            pairs = key_ring
        elif key:
            pairs = [("k1", key)]
        else:
            raise ValidationError(
                "TOTP enrolment needs AUDITMIND_TOTP_ENCRYPTION_KEY to be set — "
                "the secret must never be stored unencrypted."
            )
        ring: list[_RingKey] = []
        seen: set[str] = set()
        for key_id, raw_key in pairs:
            if not _KEY_ID_RE.match(key_id):
                raise ValidationError(
                    f"TOTP key id {key_id!r} is invalid — use letters, digits, '-' or '_', "
                    "starting with a letter or digit."
                )
            if key_id in seen:
                raise ValidationError(
                    f"TOTP key ring repeats key id {key_id!r} — each rotation needs a new id."
                )
            seen.add(key_id)
            try:
                ring.append(_RingKey(key_id=key_id, fernet=Fernet(raw_key.encode("utf-8"))))
            except (ValueError, TypeError) as exc:
                raise ValidationError(
                    "AUDITMIND_TOTP_ENCRYPTION_KEY is not a valid Fernet key. " f"{_GENERATE_HINT}"
                ) from exc
        self._ring = tuple(ring)

    @property
    def current_key_id(self) -> str:
        """The id encryption stamps — the first (newest) key in the ring."""
        return self._ring[0].key_id

    @property
    def key_ids(self) -> tuple[str, ...]:
        """Every key id in the ring, newest → oldest."""
        return tuple(entry.key_id for entry in self._ring)

    def encrypt(self, secret: str) -> str:
        current = self._ring[0]
        token = current.fernet.encrypt(secret.encode("utf-8")).decode("utf-8")
        return f"v1.{current.key_id}.{token}"

    @staticmethod
    def key_id_of(ciphertext: str) -> str | None:
        """The key id stamped on a versioned ciphertext, or ``None`` for a pre-rotation
        (bare Fernet token) ciphertext. Parses the prefix only — it never decrypts."""
        match = _CIPHERTEXT_RE.match(ciphertext)
        return match.group(1) if match else None

    def decrypt_with_key_id(self, ciphertext: str) -> tuple[str, str | None]:
        """Decrypts, returning ``(secret, key_id_that_decrypted_it)``. The key id is the
        stamped id when the ciphertext carries one, else the id of the ring key that
        succeeded (``None`` only if decryption fails — which raises instead)."""
        stamped = self.key_id_of(ciphertext)
        # Try the stamped key first when present, then the rest of the ring newest → oldest.
        # ``list.sort`` is stable, so the non-matching entries keep ring order.
        ordered = list(self._ring)
        if stamped is not None:
            ordered.sort(key=lambda entry: entry.key_id != stamped)
        token = ciphertext
        if stamped is not None:
            match = _CIPHERTEXT_RE.match(ciphertext)
            assert match is not None  # key_id_of just matched the same pattern
            token = match.group(2)
        for entry in ordered:
            try:
                return entry.fernet.decrypt(token.encode("utf-8")).decode("utf-8"), entry.key_id
            except InvalidToken:
                continue
        raise ValidationError("Stored TOTP secret could not be decrypted.")

    def decrypt(self, ciphertext: str) -> str:
        secret, _ = self.decrypt_with_key_id(ciphertext)
        return secret
