"""WebAuthn / FIDO2 ceremony verification (W3C WebAuthn Level 2), implemented against the spec
with the standard library plus ``cryptography`` — no third-party WebAuthn package.

Why hand-rolled, and why that is safe here: the ceremony's moving parts are small and fully
specified — CBOR decoding of the attestation object, authenticator-data parsing, a SHA-256
challenge/origin/rpIdHash check, and one signature verification with a COSE public key. Every
one of those is implemented below with no shortcuts (a failed check raises, it never falls
through to success), and the unit tests exercise the full ceremony end-to-end with a test
authenticator built from a real EC keypair (see ``tests/unit/test_auth_wave.py``). Attestation
trust-root validation lives in ``infrastructure/attestation_trust.py`` and is opt-in via the
policy: under the default policy ``packed`` attestation with an ``x5c`` chain is verified
against the leaf certificate's own key and expiry only, so attestation is a liveness/integrity
check, not a hardware-certification check; under a strict policy the chain must root in a
configured trust store. Registration requests ``attestation: "none"`` by default (``"direct"``
when the policy requires a trusted root); a client that sends ``packed`` anyway is still
verified, never silently trusted.

Supported: ``fmt`` ``none`` and ``packed``; COSE algorithms ES256 (-7), RS256 (-257), EdDSA (-8);
curves P-256 and Ed25519; RSA-2048+. Unsupported formats/algorithms fail closed. An unknown or
untrusted attestation root is never silently accepted: under a strict policy it is rejected
with a clear error.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import struct
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.x509 import load_der_x509_certificate

from auditmind_api.identity.domain.encoding import b64url_decode, b64url_encode
from auditmind_api.identity.infrastructure.attestation_trust import AttestationTrustPolicy
from auditmind_api.shared.errors import AuthenticationError, ValidationError

__all__ = ["AttestationTrustPolicy", "b64url_decode", "b64url_encode", "generate_challenge"]


def generate_challenge() -> bytes:
    """A fresh 32-byte challenge — one per ceremony, single-use, 10-minute expiry enforced by
    the challenge store that holds it."""
    return secrets.token_bytes(32)


# --- Minimal CBOR ------------------------------------------------------------------------
# Only what attestation objects need: unsigned/negative ints, byte/text strings, arrays, maps,
# booleans, null, and IEEE floats. Anything else (tags, indefinite lengths) is rejected —
# attestation objects produced by real authenticators never use them.


def _cbor_head(data: bytes, pos: int) -> tuple[int, int, int]:
    if pos >= len(data):
        raise ValidationError("Attestation object is truncated.")
    initial = data[pos]
    major = initial >> 5
    info = initial & 0x1F
    pos += 1
    if info < 24:
        value = info
    elif info == 24:
        if pos >= len(data):
            raise ValidationError("Attestation object is truncated.")
        value = data[pos]
        pos += 1
    elif info == 25:
        if pos + 2 > len(data):
            raise ValidationError("Attestation object is truncated.")
        value = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += 2
    elif info == 26:
        if pos + 4 > len(data):
            raise ValidationError("Attestation object is truncated.")
        value = struct.unpack(">I", data[pos : pos + 4])[0]
        pos += 4
    elif info == 27:
        if pos + 8 > len(data):
            raise ValidationError("Attestation object is truncated.")
        value = struct.unpack(">Q", data[pos : pos + 8])[0]
        pos += 8
    else:
        raise ValidationError("Attestation object uses an unsupported CBOR encoding.")
    return major, value, pos


def cbor_decode(data: bytes, pos: int = 0) -> tuple[Any, int]:
    major, value, pos = _cbor_head(data, pos)
    if major == 0:
        return value, pos
    if major == 1:
        return -1 - value, pos
    if major == 2:
        if pos + value > len(data):
            raise ValidationError("Attestation object is truncated.")
        return data[pos : pos + value], pos + value
    if major == 3:
        if pos + value > len(data):
            raise ValidationError("Attestation object is truncated.")
        return data[pos : pos + value].decode("utf-8"), pos + value
    if major == 4:
        items: list[Any] = []
        for _ in range(value):
            item, pos = cbor_decode(data, pos)
            items.append(item)
        return items, pos
    if major == 5:
        mapping: dict[Any, Any] = {}
        for _ in range(value):
            key, pos = cbor_decode(data, pos)
            item, pos = cbor_decode(data, pos)
            mapping[key] = item
        return mapping, pos
    if major == 7:
        if value == 20:
            return False, pos
        if value == 21:
            return True, pos
        if value == 22:
            return None, pos
        if value == 25:
            if pos + 2 > len(data):
                raise ValidationError("Attestation object is truncated.")
            return struct.unpack(">e", data[pos : pos + 2])[0], pos + 2
        if value == 26:
            if pos + 4 > len(data):
                raise ValidationError("Attestation object is truncated.")
            return struct.unpack(">f", data[pos : pos + 4])[0], pos + 4
        if value == 27:
            if pos + 8 > len(data):
                raise ValidationError("Attestation object is truncated.")
            return struct.unpack(">d", data[pos : pos + 8])[0], pos + 8
        raise ValidationError("Attestation object uses an unsupported CBOR simple value.")
    raise ValidationError("Attestation object uses an unsupported CBOR major type.")


def _cbor_encode_int(value: int) -> bytes:
    if value >= 0:
        major, num = 0, value
    else:
        major, num = 1, -1 - value
    if num < 24:
        return bytes([(major << 5) | num])
    if num < 256:
        return bytes([(major << 5) | 24, num])
    if num < 65536:
        return bytes([(major << 5) | 25]) + struct.pack(">H", num)
    if num < 2**32:
        return bytes([(major << 5) | 26]) + struct.pack(">I", num)
    return bytes([(major << 5) | 27]) + struct.pack(">Q", num)


def cbor_encode(value: Any) -> bytes:
    """Minimal CBOR encoder — used by the test suite's test authenticator to build attestation
    objects; the production path only ever *decodes* what a real authenticator sends."""
    if isinstance(value, bool):
        return b"\xf5" if value else b"\xf4"
    if value is None:
        return b"\xf6"
    if isinstance(value, int):
        return _cbor_encode_int(value)
    if isinstance(value, bytes):
        length = len(value)
        if length < 24:
            return bytes([0x40 | length]) + value
        if length < 256:
            return b"\x58" + bytes([length]) + value
        return b"\x59" + struct.pack(">H", length) + value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        if len(raw) < 24:
            return bytes([0x60 | len(raw)]) + raw
        if len(raw) < 256:
            return b"\x78" + bytes([len(raw)]) + raw
        return b"\x79" + struct.pack(">H", len(raw)) + raw
    if isinstance(value, list):
        prefix = bytes([0x80 | len(value)]) if len(value) < 24 else b"\x98" + bytes([len(value)])
        return prefix + b"".join(cbor_encode(item) for item in value)
    if isinstance(value, dict):
        prefix = bytes([0xA0 | len(value)]) if len(value) < 24 else b"\xb8" + bytes([len(value)])
        return prefix + b"".join(cbor_encode(k) + cbor_encode(v) for k, v in value.items())
    raise ValidationError(f"Cannot CBOR-encode value of type {type(value).__name__}.")


# --- Authenticator data ------------------------------------------------------------------


@dataclass(frozen=True)
class AuthenticatorData:
    rp_id_hash: bytes
    flags: int
    sign_count: int
    aaguid: bytes | None
    credential_id: bytes | None
    cose_public_key: bytes | None

    @property
    def user_present(self) -> bool:
        return bool(self.flags & 0x01)

    @property
    def user_verified(self) -> bool:
        return bool(self.flags & 0x04)

    @property
    def has_attested_credential_data(self) -> bool:
        return bool(self.flags & 0x40)


def parse_authenticator_data(auth_data: bytes) -> AuthenticatorData:
    """Parses authenticator data per WebAuthn §6.1: 32-byte rpIdHash, 1-byte flags, 4-byte
    big-endian signCount, then (iff the AT flag is set) attested credential data."""
    if len(auth_data) < 37:
        raise ValidationError("Authenticator data is too short.")
    rp_id_hash = auth_data[:32]
    flags = auth_data[32]
    sign_count = struct.unpack(">I", auth_data[33:37])[0]
    aaguid = credential_id = cose_public_key = None
    if flags & 0x40:
        if len(auth_data) < 55:
            raise ValidationError("Authenticator data is missing attested credential data.")
        aaguid = auth_data[37:53]
        cred_len = struct.unpack(">H", auth_data[53:55])[0]
        end = 55 + cred_len
        if len(auth_data) < end:
            raise ValidationError("Authenticator data is truncated at the credential id.")
        credential_id = auth_data[55:end]
        cose_key, _ = cbor_decode(auth_data, end)
        if not isinstance(cose_key, dict):
            raise ValidationError("COSE public key is not a CBOR map.")
        # Re-encode the parsed map to canonical bytes — the stored form must round-trip
        # through ``cose_public_key_from_bytes`` exactly.
        cose_public_key = cbor_encode(cose_key)
    return AuthenticatorData(
        rp_id_hash=rp_id_hash,
        flags=flags,
        sign_count=sign_count,
        aaguid=aaguid,
        credential_id=credential_id,
        cose_public_key=cose_public_key,
    )


# --- COSE keys ---------------------------------------------------------------------------


def _cose_key_from_bytes(cose_bytes: bytes) -> Any:
    key, _ = cbor_decode(cose_bytes)
    if not isinstance(key, dict):
        raise ValidationError("Stored COSE public key is not a CBOR map.")
    return key


def cose_public_key_to_cryptography(cose_bytes: bytes) -> Any:
    """Turns stored COSE_Key bytes back into a ``cryptography`` public key object."""
    key = _cose_key_from_bytes(cose_bytes)
    kty = key.get(1)
    alg = key.get(3)
    if kty == 2:  # EC2
        if key.get(-1) != 1 or alg != -7:
            raise ValidationError("Unsupported EC2 COSE key (only P-256 / ES256).")
        x = key.get(-2)
        y = key.get(-3)
        if not isinstance(x, bytes) or not isinstance(y, bytes):
            raise ValidationError("EC2 COSE key is missing its coordinates.")
        return ec.EllipticCurvePublicNumbers(
            int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()
        ).public_key()
    if kty == 3:  # RSA
        if alg != -257:
            raise ValidationError("Unsupported RSA COSE key (only RS256).")
        n = key.get(-1)
        e = key.get(-2)
        if not isinstance(n, bytes) or not isinstance(e, bytes):
            raise ValidationError("RSA COSE key is missing its modulus/exponent.")
        return rsa.RSAPublicNumbers(int.from_bytes(e, "big"), int.from_bytes(n, "big")).public_key()
    if kty == 1:  # OKP
        if key.get(-1) != 6 or alg != -8:
            raise ValidationError("Unsupported OKP COSE key (only Ed25519 / EdDSA).")
        x = key.get(-2)
        if not isinstance(x, bytes):
            raise ValidationError("OKP COSE key is missing its public key bytes.")
        return ed25519.Ed25519PublicKey.from_public_bytes(x)
    raise ValidationError(f"Unsupported COSE key type: {kty!r}.")


def _verify_signature(*, public_key: Any, alg: int, signature: bytes, data: bytes) -> None:
    """Verifies one signature; raises :class:`AuthenticationError` on any failure — a bad
    signature is an authentication failure, never a 500."""
    try:
        if alg == -7:  # ES256: raw r||s -> DER for cryptography
            if len(signature) != 64:
                raise AuthenticationError("Passkey signature has the wrong length.")
            r = int.from_bytes(signature[:32], "big")
            s = int.from_bytes(signature[32:], "big")
            public_key.verify(encode_dss_signature(r, s), data, ec.ECDSA(hashes.SHA256()))
        elif alg == -257:  # RS256
            public_key.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())
        elif alg == -8:  # EdDSA
            public_key.verify(signature, data)
        else:
            raise ValidationError(f"Unsupported COSE signature algorithm: {alg}.")
    except InvalidSignature as exc:
        raise AuthenticationError("Passkey signature could not be verified.") from exc
    except (ValueError, TypeError) as exc:
        raise AuthenticationError("Passkey signature could not be verified.") from exc


def _cose_alg_of(cose_bytes: bytes) -> int:
    key = _cose_key_from_bytes(cose_bytes)
    alg = key.get(3)
    if alg not in (-7, -257, -8):
        raise ValidationError(f"Unsupported COSE signature algorithm: {alg!r}.")
    return int(alg)


# --- Client data -------------------------------------------------------------------------


def _parse_client_data(client_data_json: bytes, *, expected_type: str) -> dict[str, Any]:
    try:
        data = json.loads(client_data_json.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("Client data is not valid JSON.") from exc
    if not isinstance(data, dict):
        raise ValidationError("Client data is not a JSON object.")
    if data.get("type") != expected_type:
        raise ValidationError(f"Client data type must be {expected_type!r}.")
    challenge = data.get("challenge")
    if not isinstance(challenge, str):
        raise ValidationError("Client data is missing its challenge.")
    origin = data.get("origin")
    if not isinstance(origin, str) or not origin:
        raise ValidationError("Client data is missing its origin.")
    return data


def _check_challenge_and_origin(
    *,
    client_data: dict[str, Any],
    expected_challenge: bytes,
    expected_origin: str,
) -> None:
    if b64url_decode(client_data["challenge"]) != expected_challenge:
        raise AuthenticationError("Passkey challenge does not match.")
    if client_data["origin"] != expected_origin:
        raise AuthenticationError("Passkey origin does not match this deployment.")


# --- Registration ------------------------------------------------------------------------


@dataclass(frozen=True)
class RegistrationResult:
    credential_id: str  # base64url
    public_key_cose: str  # base64url
    sign_count: int
    # What attestation the authenticator actually sent, and whether its chain was verified
    # against a configured trusted root (True only under a strict policy with a trusted chain;
    # ``"none"`` and self-attestation are never reported as trusted).
    attestation_fmt: str = "none"
    attestation_trusted: bool = False


def verify_registration(
    *,
    client_data_json: bytes,
    attestation_object: bytes,
    expected_challenge: bytes,
    rp_id: str,
    origin: str,
    trust_policy: AttestationTrustPolicy | None = None,
) -> RegistrationResult:
    """Verifies a ``navigator.credentials.create()`` response (WebAuthn §7.1).

    Raises :class:`AuthenticationError` / :class:`ValidationError` on any failed check; returns
    the credential to store only when every check passes. The ``trust_policy`` decides whether
    ``"none"`` attestation, self-attestation, and untrusted ``x5c`` chains are accepted (see
    ``infrastructure/attestation_trust.py``); ``None`` means the default policy.
    """
    policy = trust_policy if trust_policy is not None else AttestationTrustPolicy()
    client_data = _parse_client_data(client_data_json, expected_type="webauthn.create")
    _check_challenge_and_origin(
        client_data=client_data, expected_challenge=expected_challenge, expected_origin=origin
    )
    attestation, _ = cbor_decode(attestation_object)
    if not isinstance(attestation, dict):
        raise ValidationError("Attestation object is not a CBOR map.")
    fmt = attestation.get("fmt")
    if fmt not in ("none", "packed"):
        raise ValidationError(f"Unsupported attestation format: {fmt!r}.")
    auth_data_raw = attestation.get("authData")
    if not isinstance(auth_data_raw, bytes):
        raise ValidationError("Attestation object is missing authenticator data.")
    auth_data = parse_authenticator_data(auth_data_raw)
    if auth_data.rp_id_hash != hashlib.sha256(rp_id.encode("utf-8")).digest():
        raise AuthenticationError("Passkey rpIdHash does not match this deployment.")
    if not auth_data.user_present:
        raise AuthenticationError("Passkey ceremony requires user presence.")
    if not auth_data.has_attested_credential_data or auth_data.credential_id is None:
        raise ValidationError("Attestation is missing attested credential data.")
    if auth_data.cose_public_key is None:
        raise ValidationError("Attestation is missing the credential public key.")
    # The COSE key must parse and use a supported algorithm before anything is stored.
    cose_public_key_to_cryptography(auth_data.cose_public_key)

    att_stmt = attestation.get("attStmt")
    attestation_trusted = False
    if fmt == "none":
        policy.check_none_allowed()
        if att_stmt not in (None, {}):
            raise ValidationError("Attestation format 'none' must carry no statement.")
    else:  # packed — verify the attestation signature over authData || SHA256(clientDataJSON)
        if not isinstance(att_stmt, dict):
            raise ValidationError("Packed attestation is missing its statement.")
        alg = att_stmt.get("alg")
        sig = att_stmt.get("sig")
        if alg not in (-7, -257, -8) or not isinstance(sig, bytes):
            raise ValidationError("Packed attestation statement is malformed.")
        signed = auth_data_raw + hashlib.sha256(client_data_json).digest()
        x5c = att_stmt.get("x5c")
        if isinstance(x5c, list) and x5c:
            leaf_der = x5c[0]
            if not isinstance(leaf_der, bytes):
                raise ValidationError("Packed attestation certificate is malformed.")
            try:
                cert = load_der_x509_certificate(leaf_der)
            except ValueError as exc:
                raise ValidationError("Packed attestation certificate is not valid DER.") from exc
            now = datetime.now(UTC)
            if not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
                raise AuthenticationError("Packed attestation certificate is expired.")
            _verify_signature(
                public_key=cert.public_key(), alg=int(alg), signature=sig, data=signed
            )
            if policy.require_trusted_root:
                # Every chain element must be DER bytes; a non-bytes element is malformed.
                if not all(isinstance(item, bytes) for item in x5c):
                    raise ValidationError("Packed attestation certificate is malformed.")
                policy.verify_chain(list(x5c))
                attestation_trusted = True
        else:
            # Self-attestation: the signature must verify under the credential's own key.
            policy.check_self_attestation_allowed()
            _verify_signature(
                public_key=cose_public_key_to_cryptography(auth_data.cose_public_key),
                alg=int(alg),
                signature=sig,
                data=signed,
            )
    return RegistrationResult(
        credential_id=b64url_encode(auth_data.credential_id),
        public_key_cose=b64url_encode(auth_data.cose_public_key),
        sign_count=auth_data.sign_count,
        attestation_fmt=str(fmt),
        attestation_trusted=attestation_trusted,
    )


# --- Authentication ----------------------------------------------------------------------


def verify_authentication(
    *,
    credential_public_key_cose: str,
    stored_sign_count: int,
    client_data_json: bytes,
    authenticator_data: bytes,
    signature: bytes,
    expected_challenge: bytes,
    rp_id: str,
    origin: str,
) -> int:
    """Verifies a ``navigator.credentials.get()`` response (WebAuthn §7.2).

    Returns the authenticator's new sign count (the caller stores it). A sign count that does
    not increase when both the stored and the new count are non-zero means the credential may
    have been cloned — that raises :class:`AuthenticationError` and the caller must treat the
    attempt as a suspicious login.
    """
    client_data = _parse_client_data(client_data_json, expected_type="webauthn.get")
    _check_challenge_and_origin(
        client_data=client_data, expected_challenge=expected_challenge, expected_origin=origin
    )
    auth_data = parse_authenticator_data(authenticator_data)
    if auth_data.rp_id_hash != hashlib.sha256(rp_id.encode("utf-8")).digest():
        raise AuthenticationError("Passkey rpIdHash does not match this deployment.")
    if not auth_data.user_present:
        raise AuthenticationError("Passkey ceremony requires user presence.")
    public_key_cose = b64url_decode(credential_public_key_cose)
    public_key = cose_public_key_to_cryptography(public_key_cose)
    signed = authenticator_data + hashlib.sha256(client_data_json).digest()
    _verify_signature(
        public_key=public_key,
        alg=_cose_alg_of(public_key_cose),
        signature=signature,
        data=signed,
    )
    if stored_sign_count != 0 and auth_data.sign_count != 0:
        if auth_data.sign_count <= stored_sign_count:
            raise AuthenticationError(
                "Passkey sign count did not increase — the credential may have been cloned."
            )
    return auth_data.sign_count


# --- Port adapter ------------------------------------------------------------------------


class CryptographyWebAuthnVerifier:
    """The :class:`WebAuthnVerifier` port implementation — a thin adapter over the module-level
    verify functions above, so the application layer depends on the port, never on this module
    directly (hexagonal layering). The ``trust_policy`` decides the attestation rules; the
    default policy preserves the historical behaviour (``"none"`` allowed, no trusted-root
    requirement)."""

    def __init__(self, trust_policy: AttestationTrustPolicy | None = None) -> None:
        self._trust_policy = trust_policy if trust_policy is not None else AttestationTrustPolicy()

    @property
    def trust_policy(self) -> AttestationTrustPolicy:
        return self._trust_policy

    @property
    def attestation_preference(self) -> str:
        """What registration should request (``"direct"`` when a trusted root is required, so
        the client sends a full attestation statement, else ``"none"``)."""
        return self._trust_policy.attestation_preference

    def verify_registration(
        self,
        *,
        client_data_json: bytes,
        attestation_object: bytes,
        expected_challenge: bytes,
        rp_id: str,
        origin: str,
    ) -> RegistrationResult:
        return verify_registration(
            client_data_json=client_data_json,
            attestation_object=attestation_object,
            expected_challenge=expected_challenge,
            rp_id=rp_id,
            origin=origin,
            trust_policy=self._trust_policy,
        )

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
    ) -> int:
        return verify_authentication(
            credential_public_key_cose=credential_public_key_cose,
            stored_sign_count=stored_sign_count,
            client_data_json=client_data_json,
            authenticator_data=authenticator_data,
            signature=signature,
            expected_challenge=expected_challenge,
            rp_id=rp_id,
            origin=origin,
        )
