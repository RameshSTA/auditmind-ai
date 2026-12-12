"""Unit tests for the auth wave (passkeys / TOTP MFA / sessions / SSO).

Exercised entirely against in-memory fakes implementing the repository ports — no database, no
network, no real authenticator hardware. The WebAuthn ceremony is verified end-to-end with a
*test authenticator* built here from a real EC P-256 keypair: it builds genuine attestation
objects (CBOR) and signs genuine assertions, so the verifier is exercised on real cryptography,
not on canned byte strings.
"""

from __future__ import annotations

import hashlib
import json
import struct
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID

from auditmind_api.identity.application.auth_service import (
    AuthWaveService,
)
from auditmind_api.identity.domain.auth_entities import (
    EngagementMfaRequirement,
    LoginEvent,
    ProviderConfig,
    RecoveryCode,
    SessionRecord,
    SsoIdentity,
    TotpEnrollment,
    VerifiedIdentity,
    WebAuthnCredential,
)
from auditmind_api.identity.domain.entities import (
    EngagementMembership,
    EngagementRole,
    User,
)
from auditmind_api.identity.domain.ports import ChallengeRecord
from auditmind_api.identity.domain.totp import (
    generate_recovery_codes,
    normalize_recovery_code,
    provisioning_uri,
    verify_code,
)
from auditmind_api.identity.infrastructure.attestation_trust import (
    AttestationTrustPolicy,
    load_trust_policy,
)
from auditmind_api.identity.infrastructure.webauthn import (
    CryptographyWebAuthnVerifier,
    b64url_decode,
    b64url_encode,
    cbor_decode,
    cbor_encode,
)
from auditmind_api.shared.errors import AuthenticationError, ValidationError

RP_ID = "localhost"
ORIGIN = "http://localhost:3000"
DEFAULT_ENGAGEMENT = "00000000-0000-0000-0000-0000000000e1"

# Sentinel so _make_service can tell "no binder requested" (use the default
# FakeRlsBinder) apart from "binder explicitly None".
_USE_DEFAULT_BINDER: Any = object()


# --- TOTP (RFC 6238 test vectors) ---------------------------------------------------------
# Secret "12345678901234567890", base32 GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ.
# RFC 6238: T=59 -> 94287082 (8 digits); the 6-digit truncation is 287082.


def test_totp_matches_rfc6238_vector() -> None:
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert verify_code(secret, "287082", now=59.0)
    assert not verify_code(secret, "287083", now=59.0)


def test_totp_rejects_malformed_codes() -> None:
    assert not verify_code("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", "12345", now=59.0)
    assert not verify_code("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", "abcdef", now=59.0)
    assert not verify_code("not-a-secret!!", "287082", now=59.0)


def test_provisioning_uri_shape() -> None:
    uri = provisioning_uri(secret="JBSWY3DPEHPK3PXP", account_name="jane@example.com")
    assert uri.startswith("otpauth://totp/auditmind:jane%40example.com?")
    assert "secret=JBSWY3DPEHPK3PXP" in uri
    assert "issuer=auditmind" in uri


def test_recovery_codes_format_and_normalization() -> None:
    codes = generate_recovery_codes(count=10)
    assert len(codes) == 10 and len(set(codes)) == 10
    for code in codes:
        assert len(code) == 9 and code[4] == "-"
        assert normalize_recovery_code(code.lower().replace("-", " ")) == code.replace("-", "")


# --- Test authenticator -------------------------------------------------------------------


@dataclass
class FakeAuthenticator:
    """A software authenticator: holds a real P-256 key and builds real ceremony responses."""

    key: Any
    credential_id: bytes = field(default_factory=lambda: uuid.uuid4().bytes)

    @property
    def cose_key(self) -> dict[int, Any]:
        numbers = self.key.public_key().public_numbers()
        return {
            1: 2,
            3: -7,
            -1: 1,
            -2: numbers.x.to_bytes(32, "big"),
            -3: numbers.y.to_bytes(32, "big"),
        }

    def _client_data(self, *, type_: str, challenge: bytes) -> bytes:
        return json.dumps(
            {
                "type": type_,
                "challenge": b64url_encode(challenge),
                "origin": ORIGIN,
                "crossOrigin": False,
            }
        ).encode("utf-8")

    def _auth_data(self, *, sign_count: int, include_credential: bool) -> bytes:
        flags = 0x01 | (0x40 if include_credential else 0x00)
        out = (
            hashlib.sha256(RP_ID.encode()).digest() + bytes([flags]) + struct.pack(">I", sign_count)
        )
        if include_credential:
            out += b"\x00" * 16  # aaguid
            out += struct.pack(">H", len(self.credential_id))
            out += self.credential_id
            out += cbor_encode(self.cose_key)
        return out

    def make_registration(self, challenge: bytes) -> tuple[str, str]:
        client_data = self._client_data(type_="webauthn.create", challenge=challenge)
        auth_data = self._auth_data(sign_count=0, include_credential=True)
        attestation_object = cbor_encode({"fmt": "none", "authData": auth_data, "attStmt": {}})
        return b64url_encode(client_data), b64url_encode(attestation_object)

    def make_packed_registration(self, challenge: bytes) -> tuple[str, str]:
        client_data = self._client_data(type_="webauthn.create", challenge=challenge)
        auth_data = self._auth_data(sign_count=0, include_credential=True)
        signed = auth_data + hashlib.sha256(client_data).digest()
        signature = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(signature)
        raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        attestation_object = cbor_encode(
            {
                "fmt": "packed",
                "authData": auth_data,
                "attStmt": {"alg": -7, "sig": raw_sig},
            }
        )
        return b64url_encode(client_data), b64url_encode(attestation_object)

    def make_packed_registration_with_chain(
        self,
        challenge: bytes,
        *,
        chain_der: list[bytes],
        signing_key: Any,
    ) -> tuple[str, str]:
        """``packed`` attestation with an ``x5c`` chain, signed by the leaf's key."""
        client_data = self._client_data(type_="webauthn.create", challenge=challenge)
        auth_data = self._auth_data(sign_count=0, include_credential=True)
        signed = auth_data + hashlib.sha256(client_data).digest()
        signature = signing_key.sign(signed, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(signature)
        raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        attestation_object = cbor_encode(
            {
                "fmt": "packed",
                "authData": auth_data,
                "attStmt": {"alg": -7, "sig": raw_sig, "x5c": chain_der},
            }
        )
        return b64url_encode(client_data), b64url_encode(attestation_object)

    def make_assertion(self, challenge: bytes, *, sign_count: int) -> tuple[str, str, str]:
        client_data = self._client_data(type_="webauthn.get", challenge=challenge)
        auth_data = self._auth_data(sign_count=sign_count, include_credential=False)
        signed = auth_data + hashlib.sha256(client_data).digest()
        signature = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(signature)
        raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return (
            b64url_encode(client_data),
            b64url_encode(auth_data),
            b64url_encode(raw_sig),
        )


@pytest.fixture
def fake_authenticator() -> FakeAuthenticator:
    return FakeAuthenticator(key=ec.generate_private_key(ec.SECP256R1()))


def test_webauthn_registration_none_attestation(fake_authenticator: FakeAuthenticator) -> None:
    verifier = CryptographyWebAuthnVerifier()
    challenge = b"test-challenge-32-bytes-long!!"
    client_data, attestation = fake_authenticator.make_registration(challenge)
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert result.credential_id == b64url_encode(fake_authenticator.credential_id)
    assert result.sign_count == 0


def test_webauthn_registration_packed_self_attestation(
    fake_authenticator: FakeAuthenticator,
) -> None:
    verifier = CryptographyWebAuthnVerifier()
    challenge = b"packed-challenge-32-bytes-long!"
    client_data, attestation = fake_authenticator.make_packed_registration(challenge)
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert result.credential_id == b64url_encode(fake_authenticator.credential_id)


# --- Attestation trust roots (Wave D) ------------------------------------------------------
# A test CA: a self-signed root, an optional intermediate, and a leaf the authenticator
# signs with. The chain the authenticator sends is leaf-first, exactly like a real `x5c`.


def _make_test_cert(
    *,
    subject_cn: str,
    issuer_cn: str,
    subject_public_key: Any,
    issuer_private_key: Any,
    is_ca: bool,
    serial: int,
) -> Any:
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn)]))
        .public_key(subject_public_key)
        .serial_number(serial)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
    )
    return builder.sign(issuer_private_key, hashes.SHA256())


def _test_ca_chain(*, with_intermediate: bool = False) -> tuple[Any, list[bytes], bytes]:
    """Returns (leaf_signing_key, x5c_chain_der_leaf_first, trusted_root_der)."""
    root_key = ec.generate_private_key(ec.SECP256R1())
    root_cert = _make_test_cert(
        subject_cn="Test Attestation Root",
        issuer_cn="Test Attestation Root",
        subject_public_key=root_key.public_key(),
        issuer_private_key=root_key,
        is_ca=True,
        serial=1,
    )
    issuer_key, issuer_cn = root_key, "Test Attestation Root"
    chain: list[bytes] = []
    if with_intermediate:
        intermediate_key = ec.generate_private_key(ec.SECP256R1())
        intermediate_cert = _make_test_cert(
            subject_cn="Test Attestation Intermediate",
            issuer_cn="Test Attestation Root",
            subject_public_key=intermediate_key.public_key(),
            issuer_private_key=root_key,
            is_ca=True,
            serial=2,
        )
        chain.append(intermediate_cert.public_bytes(Encoding.DER))
        issuer_key, issuer_cn = intermediate_key, "Test Attestation Intermediate"
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = _make_test_cert(
        subject_cn="Test Authenticator",
        issuer_cn=issuer_cn,
        subject_public_key=leaf_key.public_key(),
        issuer_private_key=issuer_key,
        is_ca=False,
        serial=3,
    )
    chain.insert(0, leaf_cert.public_bytes(Encoding.DER))
    chain.append(root_cert.public_bytes(Encoding.DER))
    return leaf_key, chain, root_cert.public_bytes(Encoding.DER)


def _strict_policy(*, roots: tuple[bytes, ...], allow_none: bool = True) -> AttestationTrustPolicy:
    return AttestationTrustPolicy(
        allow_none=allow_none, require_trusted_root=True, trusted_roots=roots
    )


def test_webauthn_packed_x5c_trusted_root_accepted(
    fake_authenticator: FakeAuthenticator,
) -> None:
    leaf_key, chain, root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier(trust_policy=_strict_policy(roots=(root_der,)))
    challenge = b"trusted-chain-32-bytes-long-ok"
    client_data, attestation = fake_authenticator.make_packed_registration_with_chain(
        challenge, chain_der=chain, signing_key=leaf_key
    )
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert result.attestation_fmt == "packed"
    assert result.attestation_trusted is True


def test_webauthn_packed_x5c_trusted_root_accepted_via_intermediate(
    fake_authenticator: FakeAuthenticator,
) -> None:
    leaf_key, chain, root_der = _test_ca_chain(with_intermediate=True)
    assert len(chain) == 3  # leaf, intermediate, root
    verifier = CryptographyWebAuthnVerifier(trust_policy=_strict_policy(roots=(root_der,)))
    challenge = b"intermediate-chain-32-bytes-ok"
    client_data, attestation = fake_authenticator.make_packed_registration_with_chain(
        challenge, chain_der=chain, signing_key=leaf_key
    )
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert result.attestation_trusted is True


def test_webauthn_packed_x5c_untrusted_root_rejected(
    fake_authenticator: FakeAuthenticator,
) -> None:
    leaf_key, chain, _root_der = _test_ca_chain()
    # A *different* root in the store: the presented chain roots nowhere trusted.
    _, _, other_root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier(trust_policy=_strict_policy(roots=(other_root_der,)))
    challenge = b"untrusted-chain-32-bytes-long!"
    client_data, attestation = fake_authenticator.make_packed_registration_with_chain(
        challenge, chain_der=chain, signing_key=leaf_key
    )
    with pytest.raises(AuthenticationError, match="trusted attestation root"):
        verifier.verify_registration(
            client_data_json=b64url_decode(client_data),
            attestation_object=b64url_decode(attestation),
            expected_challenge=challenge,
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_webauthn_packed_x5c_rejected_when_no_roots_configured(
    fake_authenticator: FakeAuthenticator,
) -> None:
    leaf_key, chain, _root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier(trust_policy=_strict_policy(roots=()))
    challenge = b"no-roots-configured-32-bytes-o"
    client_data, attestation = fake_authenticator.make_packed_registration_with_chain(
        challenge, chain_der=chain, signing_key=leaf_key
    )
    with pytest.raises(AuthenticationError, match="no attestation roots are configured"):
        verifier.verify_registration(
            client_data_json=b64url_decode(client_data),
            attestation_object=b64url_decode(attestation),
            expected_challenge=challenge,
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_webauthn_packed_x5c_untrusted_root_still_accepted_under_default_policy(
    fake_authenticator: FakeAuthenticator,
) -> None:
    # The default policy is deliberately permissive: the leaf key + expiry are checked, the
    # root is not. The result must say so — trusted stays False.
    leaf_key, chain, _root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier()
    challenge = b"default-policy-32-bytes-long-o"
    client_data, attestation = fake_authenticator.make_packed_registration_with_chain(
        challenge, chain_der=chain, signing_key=leaf_key
    )
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert result.attestation_fmt == "packed"
    assert result.attestation_trusted is False


def test_webauthn_self_attestation_rejected_under_strict_policy(
    fake_authenticator: FakeAuthenticator,
) -> None:
    _, _, root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier(trust_policy=_strict_policy(roots=(root_der,)))
    challenge = b"strict-self-attest-32-bytes-ok"
    client_data, attestation = fake_authenticator.make_packed_registration(challenge)
    with pytest.raises(AuthenticationError, match="Self-attestation is not accepted"):
        verifier.verify_registration(
            client_data_json=b64url_decode(client_data),
            attestation_object=b64url_decode(attestation),
            expected_challenge=challenge,
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_webauthn_none_rejected_when_allow_none_false(
    fake_authenticator: FakeAuthenticator,
) -> None:
    _, _, root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier(
        trust_policy=_strict_policy(roots=(root_der,), allow_none=False)
    )
    challenge = b"none-disallowed-32-bytes-long-o"
    client_data, attestation = fake_authenticator.make_registration(challenge)
    with pytest.raises(AuthenticationError, match="'none' is not accepted"):
        verifier.verify_registration(
            client_data_json=b64url_decode(client_data),
            attestation_object=b64url_decode(attestation),
            expected_challenge=challenge,
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_webauthn_none_allowed_when_explicitly_configured_under_strict_policy(
    fake_authenticator: FakeAuthenticator,
) -> None:
    # Strict about chains, explicit about "none": platform authenticators keep working.
    _, _, root_der = _test_ca_chain()
    verifier = CryptographyWebAuthnVerifier(
        trust_policy=_strict_policy(roots=(root_der,), allow_none=True)
    )
    challenge = b"none-explicitly-ok-32-bytes-lon"
    client_data, attestation = fake_authenticator.make_registration(challenge)
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert result.attestation_fmt == "none"
    assert result.attestation_trusted is False


def test_attestation_trust_policy_loads_pem_bundle(tmp_path: Any) -> None:
    _, _, root_der = _test_ca_chain()
    from cryptography.x509 import load_der_x509_certificate

    root_cert = load_der_x509_certificate(root_der)
    bundle = tmp_path / "roots.pem"
    bundle.write_text(root_cert.public_bytes(Encoding.PEM).decode("utf-8"))
    policy = load_trust_policy(allow_none=True, require_trusted_root=True, roots_path=str(bundle))
    assert len(policy.trusted_roots) == 1
    assert policy.is_trusted_root(root_der)
    with pytest.raises(ValueError):
        load_trust_policy(
            allow_none=True, require_trusted_root=True, roots_path=str(tmp_path / "nope.pem")
        )
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate\n")
    with pytest.raises(ValueError):
        load_trust_policy(allow_none=True, require_trusted_root=True, roots_path=str(bad))


def test_webauthn_registration_rejects_wrong_challenge(
    fake_authenticator: FakeAuthenticator,
) -> None:
    verifier = CryptographyWebAuthnVerifier()
    client_data, attestation = fake_authenticator.make_registration(b"real-challenge-32-bytes-ok!")
    with pytest.raises(AuthenticationError):
        verifier.verify_registration(
            client_data_json=b64url_decode(client_data),
            attestation_object=b64url_decode(attestation),
            expected_challenge=b"different-challenge-32-bytes!",
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_webauthn_registration_rejects_wrong_origin(
    fake_authenticator: FakeAuthenticator,
) -> None:
    verifier = CryptographyWebAuthnVerifier()
    challenge = b"origin-challenge-32-bytes-long!"
    client_data, attestation = fake_authenticator.make_registration(challenge)
    with pytest.raises(AuthenticationError):
        verifier.verify_registration(
            client_data_json=b64url_decode(client_data),
            attestation_object=b64url_decode(attestation),
            expected_challenge=challenge,
            rp_id=RP_ID,
            origin="https://evil.example.com",
        )


def test_webauthn_authentication_round_trip_and_counter(
    fake_authenticator: FakeAuthenticator,
) -> None:
    verifier = CryptographyWebAuthnVerifier()
    reg_challenge = b"reg-challenge-32-bytes-long-ok!"
    client_data, attestation = fake_authenticator.make_registration(reg_challenge)
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=reg_challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    auth_challenge = b"auth-challenge-32-bytes-long-ok"
    c, a, s = fake_authenticator.make_assertion(auth_challenge, sign_count=1)
    new_count = verifier.verify_authentication(
        credential_public_key_cose=result.public_key_cose,
        stored_sign_count=0,
        client_data_json=b64url_decode(c),
        authenticator_data=b64url_decode(a),
        signature=b64url_decode(s),
        expected_challenge=auth_challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    assert new_count == 1
    # Replaying the same assertion (same counter) must fail — clone detection.
    with pytest.raises(AuthenticationError):
        verifier.verify_authentication(
            credential_public_key_cose=result.public_key_cose,
            stored_sign_count=1,
            client_data_json=b64url_decode(c),
            authenticator_data=b64url_decode(a),
            signature=b64url_decode(s),
            expected_challenge=auth_challenge,
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_webauthn_authentication_rejects_tampered_signature(
    fake_authenticator: FakeAuthenticator,
) -> None:
    verifier = CryptographyWebAuthnVerifier()
    reg_challenge = b"reg2-challenge-32-bytes-long-ok"
    client_data, attestation = fake_authenticator.make_registration(reg_challenge)
    result = verifier.verify_registration(
        client_data_json=b64url_decode(client_data),
        attestation_object=b64url_decode(attestation),
        expected_challenge=reg_challenge,
        rp_id=RP_ID,
        origin=ORIGIN,
    )
    auth_challenge = b"auth2-challenge-32-bytes-long-o"
    c, a, s = fake_authenticator.make_assertion(auth_challenge, sign_count=1)
    tampered = bytearray(b64url_decode(s))
    tampered[0] ^= 0xFF
    with pytest.raises(AuthenticationError):
        verifier.verify_authentication(
            credential_public_key_cose=result.public_key_cose,
            stored_sign_count=0,
            client_data_json=b64url_decode(c),
            authenticator_data=b64url_decode(a),
            signature=bytes(tampered),
            expected_challenge=auth_challenge,
            rp_id=RP_ID,
            origin=ORIGIN,
        )


def test_cbor_round_trip() -> None:
    value = {"fmt": "none", "authData": b"\x01\x02\x03", "count": 42, "ok": True}
    decoded, _ = cbor_decode(cbor_encode(value))
    assert decoded == value


# --- Service fakes ------------------------------------------------------------------------


class FakeUserRepository:
    def __init__(self) -> None:
        self._users: dict[str, User] = {}

    def add(self, user: User) -> None:
        self._users[user.id] = user

    async def get_by_id(self, user_id: str) -> User | None:
        return self._users.get(user_id)

    async def get_by_entra_object_id(self, entra_object_id: str) -> User | None:
        return next((u for u in self._users.values() if u.entra_object_id == entra_object_id), None)

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self._users.values() if u.email == email), None)

    async def create(self, *, entra_object_id: str, display_name: str, email: str) -> User:
        user = User(
            id=f"user-{len(self._users) + 1}",
            entra_object_id=entra_object_id,
            display_name=display_name,
            email=email,
            created_at=datetime.now(UTC),
        )
        self._users[user.id] = user
        return user


class FakeMembershipRepository:
    def __init__(self, memberships: list[EngagementMembership] | None = None) -> None:
        self._memberships = memberships or []

    async def get_membership(
        self, *, user_id: str, engagement_id: str
    ) -> EngagementMembership | None:
        return next(
            (
                m
                for m in self._memberships
                if m.user_id == user_id and m.engagement_id == engagement_id
            ),
            None,
        )

    async def add_member(
        self, *, engagement_id: str, user_id: str, role: EngagementRole
    ) -> EngagementMembership:
        membership = EngagementMembership(
            engagement_id=engagement_id,
            user_id=user_id,
            role=role,
            granted_at=datetime.now(UTC),
        )
        self._memberships.append(membership)
        return membership

    async def list_for_current_user(self) -> list[EngagementMembership]:
        return list(self._memberships)

    async def list_roster_for_engagement(self, engagement_id: str) -> list[Any]:
        return []

    async def list_for_current_user_with_engagement_names(self) -> list[Any]:
        return []


class _OrderRecordingMembershipRepository(FakeMembershipRepository):
    """Records whether the RLS binder had already been called at the moment
    the membership lookup ran — the regression probe for the 9 Dec 2026
    login 500 (trace 04d986b7dc2850e012dfc5c6042280b9), where the lookup ran
    with no RLS context bound at all."""

    def __init__(
        self, binder: FakeRlsBinder, memberships: list[EngagementMembership] | None = None
    ) -> None:
        super().__init__(memberships)
        self._binder = binder
        self.bound_at_lookup: list[bool] = []

    async def get_membership(
        self, *, user_id: str, engagement_id: str
    ) -> EngagementMembership | None:
        self.bound_at_lookup.append(user_id in self._binder.bound)
        return await super().get_membership(user_id=user_id, engagement_id=engagement_id)


class FakeCredentialRepository:
    def __init__(self) -> None:
        self._hashes: dict[str, str] = {}

    async def create(self, *, user_id: str, password_hash: str) -> None:
        self._hashes[user_id] = password_hash

    async def get_password_hash(self, user_id: str) -> str | None:
        return self._hashes.get(user_id)


class FakePasswordHasher:
    def hash(self, password: str) -> str:
        return f"hashed:{password}"

    def verify(self, password: str, password_hash: str) -> bool:
        return password_hash == f"hashed:{password}"


class FakeChallengeStore:
    def __init__(self) -> None:
        self._records: dict[str, ChallengeRecord] = {}

    async def create(
        self,
        *,
        purpose: str,
        user_id: str | None,
        challenge: bytes,
        metadata: dict[str, Any],
        expires_in_seconds: int,
    ) -> ChallengeRecord:
        record = ChallengeRecord(
            id=str(uuid.uuid4()),
            purpose=purpose,
            user_id=user_id,
            challenge=challenge,
            metadata=metadata,
            expires_at=datetime.now(UTC) + timedelta(seconds=expires_in_seconds),
        )
        self._records[record.id] = record
        return record

    async def consume(self, *, challenge_id: str, purpose: str) -> ChallengeRecord | None:
        record = self._records.pop(challenge_id, None)
        if record is None or record.purpose != purpose:
            return None
        if record.expires_at <= datetime.now(UTC):
            return None
        return record


class FakePasskeyRepository:
    def __init__(self) -> None:
        self._credentials: dict[str, WebAuthnCredential] = {}

    async def list_for_user(self, user_id: str) -> list[WebAuthnCredential]:
        return [c for c in self._credentials.values() if c.user_id == user_id]

    async def get_by_credential_id(self, credential_id: str) -> WebAuthnCredential | None:
        return self._credentials.get(credential_id)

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
        credential = WebAuthnCredential(
            id=str(uuid.uuid4()),
            user_id=user_id,
            credential_id=credential_id,
            public_key_cose=public_key_cose,
            sign_count=sign_count,
            transports=transports,
            name=name,
            created_at=datetime.now(UTC),
        )
        self._credentials[credential_id] = credential
        return credential

    async def update_sign_count(self, *, credential_id: str, sign_count: int) -> None:
        credential = self._credentials[credential_id]
        self._credentials[credential_id] = WebAuthnCredential(
            id=credential.id,
            user_id=credential.user_id,
            credential_id=credential.credential_id,
            public_key_cose=credential.public_key_cose,
            sign_count=sign_count,
            transports=credential.transports,
            name=credential.name,
            created_at=credential.created_at,
            last_used_at=datetime.now(UTC),
        )

    async def delete(self, *, user_id: str, credential_id: str) -> bool:
        credential = self._credentials.get(credential_id)
        if credential is None or credential.user_id != user_id:
            return False
        del self._credentials[credential_id]
        return True


class FakeTotpRepository:
    def __init__(self) -> None:
        self._enrolments: dict[str, TotpEnrollment] = {}

    async def get(self, user_id: str) -> TotpEnrollment | None:
        return self._enrolments.get(user_id)

    async def create(
        self,
        *,
        user_id: str,
        encrypted_secret: str,
        encryption_key_id: str | None = None,
    ) -> TotpEnrollment:
        enrolment = TotpEnrollment(
            user_id=user_id,
            encrypted_secret=encrypted_secret,
            verified=False,
            encryption_key_id=encryption_key_id,
        )
        self._enrolments[user_id] = enrolment
        return enrolment

    async def update_encrypted_secret(
        self,
        *,
        user_id: str,
        encrypted_secret: str,
        encryption_key_id: str | None,
    ) -> None:
        enrolment = self._enrolments.get(user_id)
        if enrolment is not None:
            self._enrolments[user_id] = TotpEnrollment(
                user_id=user_id,
                encrypted_secret=encrypted_secret,
                verified=enrolment.verified,
                created_at=enrolment.created_at,
                verified_at=enrolment.verified_at,
                encryption_key_id=encryption_key_id,
            )

    async def list_all(self) -> list[TotpEnrollment]:
        return list(self._enrolments.values())

    async def mark_verified(self, user_id: str) -> None:
        enrolment = self._enrolments[user_id]
        self._enrolments[user_id] = TotpEnrollment(
            user_id=user_id,
            encrypted_secret=enrolment.encrypted_secret,
            verified=True,
            verified_at=datetime.now(UTC),
            encryption_key_id=enrolment.encryption_key_id,
        )

    async def delete(self, user_id: str) -> None:
        self._enrolments.pop(user_id, None)


class FakeTotpCipher:
    """Test-only passthrough cipher — the real Fernet cipher is covered by its own test below."""

    current_key_id = "fake-k1"

    def encrypt(self, secret: str) -> str:
        return f"enc:{secret}"

    def decrypt(self, ciphertext: str) -> str:
        assert ciphertext.startswith("enc:")
        return ciphertext[4:]


class FakeRecoveryCodeRepository:
    def __init__(self) -> None:
        self._codes: dict[str, RecoveryCode] = {}

    async def replace_all(self, *, user_id: str, code_hashes: list[str]) -> None:
        for code_id in [c.id for c in self._codes.values() if c.user_id == user_id]:
            del self._codes[code_id]
        for code_hash in code_hashes:
            code = RecoveryCode(id=str(uuid.uuid4()), user_id=user_id, code_hash=code_hash)
            self._codes[code.id] = code

    async def list_unused(self, user_id: str) -> list[RecoveryCode]:
        return [c for c in self._codes.values() if c.user_id == user_id and c.used_at is None]

    async def mark_used(self, *, code_id: str) -> None:
        code = self._codes[code_id]
        self._codes[code_id] = RecoveryCode(
            id=code.id,
            user_id=code.user_id,
            code_hash=code.code_hash,
            used_at=datetime.now(UTC),
        )

    async def count_unused(self, user_id: str) -> int:
        return len(await self.list_unused(user_id))


class FakeSessionRepository:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionRecord] = {}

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
        now = datetime.now(UTC)
        record = SessionRecord(
            id=str(uuid.uuid4()),
            user_id=user_id,
            family_id=family_id,
            refresh_token_hash=refresh_token_hash,
            device_label=device_label,
            ip_address=ip_address,
            user_agent=user_agent,
            created_at=now,
            expires_at=expires_at,
            rotated_from_id=rotated_from_id,
        )
        self._sessions[record.id] = record
        return record

    async def get_by_token_hash(self, refresh_token_hash: str) -> SessionRecord | None:
        return next(
            (s for s in self._sessions.values() if s.refresh_token_hash == refresh_token_hash),
            None,
        )

    async def get_by_id(self, session_id: str) -> SessionRecord | None:
        return self._sessions.get(session_id)

    async def list_for_user(self, user_id: str) -> list[SessionRecord]:
        return [s for s in self._sessions.values() if s.user_id == user_id]

    async def revoke(self, session_id: str) -> None:
        record = self._sessions.get(session_id)
        if record is not None:
            self._sessions[session_id] = SessionRecord(
                id=record.id,
                user_id=record.user_id,
                family_id=record.family_id,
                refresh_token_hash=record.refresh_token_hash,
                device_label=record.device_label,
                ip_address=record.ip_address,
                user_agent=record.user_agent,
                created_at=record.created_at,
                expires_at=record.expires_at,
                last_used_at=record.last_used_at,
                rotated_from_id=record.rotated_from_id,
                revoked_at=datetime.now(UTC),
            )

    async def revoke_family(self, family_id: str) -> None:
        for record in list(self._sessions.values()):
            if record.family_id == family_id:
                await self.revoke(record.id)

    async def revoke_all_for_user(self, user_id: str) -> None:
        for record in list(self._sessions.values()):
            if record.user_id == user_id:
                await self.revoke(record.id)


class FakeLoginEventRecorder:
    def __init__(self) -> None:
        self.events: list[LoginEvent] = []

    async def record(self, event: LoginEvent) -> None:
        self.events.append(event)


class FakeSsoRepository:
    def __init__(self) -> None:
        self._identities: dict[str, SsoIdentity] = {}

    async def get_by_provider(self, *, provider: str, provider_subject: str) -> SsoIdentity | None:
        return next(
            (
                i
                for i in self._identities.values()
                if i.provider == provider and i.provider_subject == provider_subject
            ),
            None,
        )

    async def get_by_user(self, *, user_id: str, provider: str) -> SsoIdentity | None:
        return next(
            (
                i
                for i in self._identities.values()
                if i.user_id == user_id and i.provider == provider
            ),
            None,
        )

    async def create(
        self, *, user_id: str, provider: str, provider_subject: str, email: str
    ) -> SsoIdentity:
        identity = SsoIdentity(
            id=str(uuid.uuid4()),
            user_id=user_id,
            provider=provider,
            provider_subject=provider_subject,
            email=email,
        )
        self._identities[identity.id] = identity
        return identity


class FakeEngagementMfaRepository:
    def __init__(self) -> None:
        self._requirements: dict[str, EngagementMfaRequirement] = {}

    async def get(self, engagement_id: str) -> EngagementMfaRequirement | None:
        return self._requirements.get(engagement_id)

    async def set_required(
        self, *, engagement_id: str, mfa_required: bool, updated_by_user_id: str
    ) -> EngagementMfaRequirement:
        requirement = EngagementMfaRequirement(
            engagement_id=engagement_id,
            mfa_required=mfa_required,
            updated_by_user_id=updated_by_user_id,
        )
        self._requirements[engagement_id] = requirement
        return requirement


class FakeRlsBinder:
    def __init__(self) -> None:
        self.bound: list[str] = []

    async def bind(self, *, user_id: str) -> None:
        self.bound.append(user_id)


class FakeOidcClient:
    """Returns a fixed discovery document and a fixed verified identity — the HTTP and JWT
    verification legs are covered by ``test_auth.py``'s JWKS tests and the OIDC module's own
    shape; this fake proves the service's state/nonce/link-or-create logic."""

    def __init__(self, verified: VerifiedIdentity | None = None) -> None:
        self.verified = verified or VerifiedIdentity(
            provider="google",
            provider_subject="google-sub-1",
            email="sso.user@example.com",
            display_name="SSO User",
        )

    async def discover(self) -> dict[str, Any]:
        return {
            "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_endpoint": "https://oauth2.googleapis.com/token",
            "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
        }

    def build_authorization_request(self, *, authorization_endpoint: str) -> Any:
        from auditmind_api.identity.domain.auth_entities import AuthorizationRequest

        return AuthorizationRequest(
            authorization_url=f"{authorization_endpoint}?client_id=test",
            state="test-state",
            nonce="test-nonce",
            code_verifier="test-verifier",
        )

    async def exchange_code(
        self, *, token_endpoint: str, code: str, code_verifier: str
    ) -> dict[str, Any]:
        assert code == "auth-code-1"
        assert code_verifier == "test-verifier"
        return {"id_token": "fake-id-token", "access_token": "fake-access-token"}

    async def verify_id_token(
        self, *, id_token: str, jwks_uri: str, expected_nonce: str
    ) -> VerifiedIdentity:
        assert id_token == "fake-id-token"
        assert expected_nonce == "test-nonce"
        return self.verified


def _make_user(*, user_id: str = "user-1", email: str = "jane@example.com") -> User:
    return User(
        id=user_id,
        entra_object_id=f"local:{user_id}",
        display_name="Jane Doe",
        email=email,
        created_at=datetime.now(UTC),
    )


def _make_service(
    *,
    users: FakeUserRepository | None = None,
    memberships: FakeMembershipRepository | None = None,
    credentials: FakeCredentialRepository | None = None,
    passkeys: FakePasskeyRepository | None = None,
    totp_repo: FakeTotpRepository | None = None,
    sessions: FakeSessionRepository | None = None,
    sso_repo: FakeSsoRepository | None = None,
    mfa_repo: FakeEngagementMfaRepository | None = None,
    events: FakeLoginEventRecorder | None = None,
    provider_configs: dict[str, ProviderConfig] | None = None,
    oidc_factory: Any = None,
    webauthn_verifier: Any = None,
    totp_cipher: Any = None,
    rls_binder: Any = _USE_DEFAULT_BINDER,
) -> AuthWaveService:
    users = users or FakeUserRepository()
    return AuthWaveService(
        user_repository=users,
        membership_repository=memberships or FakeMembershipRepository(),
        credential_repository=credentials or FakeCredentialRepository(),
        password_hasher=FakePasswordHasher(),
        passkey_repository=passkeys or FakePasskeyRepository(),
        totp_repository=totp_repo or FakeTotpRepository(),
        recovery_code_repository=FakeRecoveryCodeRepository(),
        session_repository=sessions or FakeSessionRepository(),
        sso_repository=sso_repo or FakeSsoRepository(),
        engagement_mfa_repository=mfa_repo or FakeEngagementMfaRepository(),
        challenge_store=FakeChallengeStore(),
        webauthn_verifier=webauthn_verifier or CryptographyWebAuthnVerifier(),
        provider_configs=provider_configs or {},
        oidc_client_factory=oidc_factory or (lambda config: FakeOidcClient()),
        rp_id=RP_ID,
        rp_name="auditmind",
        origin=ORIGIN,
        default_engagement_id=DEFAULT_ENGAGEMENT,
        totp_cipher=totp_cipher or FakeTotpCipher(),
        rls_context_binder=FakeRlsBinder() if rls_binder is _USE_DEFAULT_BINDER else rls_binder,
        login_event_recorder=events or FakeLoginEventRecorder(),
    )


async def _enable_totp(service: AuthWaveService, user: User) -> list[str]:
    """Runs the enrolment flow with the RFC 6238 test secret's code path: enrol, then confirm
    with the *current* code for the enrolled secret."""
    from auditmind_api.identity.domain.totp import _hotp

    start = await service.start_totp_enrolment(user)
    # The enrolled secret is random; compute its current code directly.
    code = _hotp(start.secret, int(datetime.now(UTC).timestamp() // 30))
    return await service.confirm_totp_enrolment(user_id=user.id, code=code)


async def test_passkey_registration_requests_direct_attestation_under_strict_policy() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    _, _, root_der = _test_ca_chain()
    strict_service = _make_service(
        users=users,
        webauthn_verifier=CryptographyWebAuthnVerifier(
            trust_policy=_strict_policy(roots=(root_der,))
        ),
    )
    started = await strict_service.start_passkey_registration(user)
    assert started["options"]["attestation"] == "direct"
    default_service = _make_service(users=users)
    started_default = await default_service.start_passkey_registration(user)
    assert started_default["options"]["attestation"] == "none"


# --- Service tests ------------------------------------------------------------------------


async def test_password_login_without_mfa_issues_session() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    service = _make_service(users=users, credentials=credentials)
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert not outcome.mfa_required
    assert outcome.session is not None and outcome.refresh_token is not None


async def test_password_login_rejects_wrong_password() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    service = _make_service(users=users, credentials=credentials)
    with pytest.raises(AuthenticationError):
        await service.login_with_password(
            email="jane@example.com",
            password="wrong-password",
            ip_address="203.0.113.1",
            user_agent="TestBrowser/1.0",
        )


async def test_totp_enrolment_then_password_login_requires_mfa() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    service = _make_service(users=users, credentials=credentials)
    codes = await _enable_totp(service, user)
    assert len(codes) == 10
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.mfa_required and outcome.challenge_id is not None
    assert outcome.session is None and outcome.refresh_token is None
    # Wrong code fails; the challenge is single-use, so a second attempt needs a fresh login.
    with pytest.raises(AuthenticationError):
        await service.complete_mfa_login(
            challenge_id=outcome.challenge_id,
            code="000000",
            ip_address="203.0.113.1",
            user_agent="TestBrowser/1.0",
        )


async def test_mfa_login_completes_with_totp_code_and_recovery_code() -> None:
    from auditmind_api.identity.domain.totp import _hotp

    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    totp_repo = FakeTotpRepository()
    service = _make_service(users=users, credentials=credentials, totp_repo=totp_repo)
    codes = await _enable_totp(service, user)
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.challenge_id is not None
    # Recovery code path: single-use, then it stops working.
    completed = await service.complete_mfa_login(
        challenge_id=outcome.challenge_id,
        recovery_code=codes[0],
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert completed.session is not None
    outcome2 = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome2.challenge_id is not None
    with pytest.raises(AuthenticationError):
        await service.complete_mfa_login(
            challenge_id=outcome2.challenge_id,
            recovery_code=codes[0],
            ip_address="203.0.113.1",
            user_agent="TestBrowser/1.0",
        )
    # TOTP code path still works for the remaining challenge's replacement login.
    outcome3 = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome3.challenge_id is not None
    enrolment = await totp_repo.get(user.id)
    assert enrolment is not None
    secret = FakeTotpCipher().decrypt(enrolment.encrypted_secret)
    code = _hotp(secret, int(datetime.now(UTC).timestamp() // 30))
    completed3 = await service.complete_mfa_login(
        challenge_id=outcome3.challenge_id,
        code=code,
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert completed3.refresh_token is not None


async def test_engagement_mfa_requirement_forces_mfa_without_totp() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    memberships = FakeMembershipRepository(
        [
            EngagementMembership(
                engagement_id=DEFAULT_ENGAGEMENT,
                user_id=user.id,
                role=EngagementRole.AUDITOR,
                granted_at=datetime.now(UTC),
            )
        ]
    )
    mfa_repo = FakeEngagementMfaRepository()
    await mfa_repo.set_required(
        engagement_id=DEFAULT_ENGAGEMENT, mfa_required=True, updated_by_user_id="admin-1"
    )
    service = _make_service(
        users=users, credentials=credentials, memberships=memberships, mfa_repo=mfa_repo
    )
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.mfa_required


async def test_password_login_binds_rls_context_before_membership_lookup() -> None:
    """Regression for the 9 Dec 2026 login 500 (trace
    04d986b7dc2850e012dfc5c6042280b9): login_with_password ran _mfa_needed —
    which reads identity.engagement_members — with no RLS context bound, so
    the policy's current_setting(...)::uuid cast blew up on the empty
    string and broke ALL password logins. The binder must be called with
    the authenticated user's id BEFORE the membership lookup runs, and the
    login must succeed."""
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    binder = FakeRlsBinder()
    memberships = _OrderRecordingMembershipRepository(
        binder,
        [
            EngagementMembership(
                engagement_id=DEFAULT_ENGAGEMENT,
                user_id=user.id,
                role=EngagementRole.AUDITOR,
                granted_at=datetime.now(UTC),
            )
        ],
    )
    mfa_repo = FakeEngagementMfaRepository()
    await mfa_repo.set_required(
        engagement_id=DEFAULT_ENGAGEMENT, mfa_required=True, updated_by_user_id="admin-1"
    )
    service = _make_service(
        users=users,
        credentials=credentials,
        memberships=memberships,
        mfa_repo=mfa_repo,
        rls_binder=binder,
    )
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert binder.bound == [user.id]
    assert memberships.bound_at_lookup == [True]
    # The membership was visible, so the engagement's MFA requirement fired.
    assert outcome.mfa_required and outcome.challenge_id is not None


async def test_password_login_without_rls_binder_still_succeeds() -> None:
    """The binder is optional (None in some service constructions) — login
    must not crash when there is nothing to bind."""
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    service = _make_service(users=users, credentials=credentials, rls_binder=None)
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert not outcome.mfa_required
    assert outcome.session is not None


async def test_passkey_registration_then_login_round_trip(
    fake_authenticator: FakeAuthenticator,
) -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    service = _make_service(users=users)
    started = await service.start_passkey_registration(user)
    options = started["options"]
    challenge = b64url_decode(options["challenge"])
    client_data, attestation = fake_authenticator.make_registration(challenge)
    credential = await service.finish_passkey_registration(
        user_id=user.id,
        challenge_id=started["challenge_id"],
        client_data_json=client_data,
        attestation_object=attestation,
        transports=("internal",),
        name="My laptop",
    )
    assert credential.credential_id == b64url_encode(fake_authenticator.credential_id)
    assert len(await service.list_passkeys(user.id)) == 1
    # Login with the same authenticator.
    started_login = await service.start_passkey_login(email="jane@example.com")
    login_challenge = b64url_decode(started_login["options"]["challenge"])
    c, a, s = fake_authenticator.make_assertion(login_challenge, sign_count=1)
    outcome = await service.finish_passkey_login(
        challenge_id=started_login["challenge_id"],
        credential_id=credential.credential_id,
        client_data_json=c,
        authenticator_data=a,
        signature=s,
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.user.id == user.id
    assert outcome.refresh_token is not None
    # The stored sign count advanced, so the same assertion cannot replay.
    assert (await service.list_passkeys(user.id))[0].sign_count == 1


async def test_passkey_challenge_is_single_use(
    fake_authenticator: FakeAuthenticator,
) -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    service = _make_service(users=users)
    started = await service.start_passkey_registration(user)
    challenge = b64url_decode(started["options"]["challenge"])
    client_data, attestation = fake_authenticator.make_registration(challenge)
    await service.finish_passkey_registration(
        user_id=user.id,
        challenge_id=started["challenge_id"],
        client_data_json=client_data,
        attestation_object=attestation,
    )
    with pytest.raises(AuthenticationError):
        await service.finish_passkey_registration(
            user_id=user.id,
            challenge_id=started["challenge_id"],
            client_data_json=client_data,
            attestation_object=attestation,
        )


async def test_delete_last_passkey_refused_when_it_is_the_only_factor(
    fake_authenticator: FakeAuthenticator,
) -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    service = _make_service(users=users)
    started = await service.start_passkey_registration(user)
    challenge = b64url_decode(started["options"]["challenge"])
    client_data, attestation = fake_authenticator.make_registration(challenge)
    credential = await service.finish_passkey_registration(
        user_id=user.id,
        challenge_id=started["challenge_id"],
        client_data_json=client_data,
        attestation_object=attestation,
    )
    with pytest.raises(ValidationError):
        await service.delete_passkey(user_id=user.id, credential_id=credential.credential_id)


async def test_refresh_token_rotation_and_reuse_detection() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    sessions = FakeSessionRepository()
    events = FakeLoginEventRecorder()
    service = _make_service(users=users, credentials=credentials, sessions=sessions, events=events)
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.refresh_token is not None
    rotated = await service.refresh_session(
        refresh_token=outcome.refresh_token,
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert rotated.refresh_token != outcome.refresh_token
    assert rotated.session.family_id == outcome.session.family_id  # type: ignore[union-attr]
    # Replaying the old (already-rotated) token is reuse: the family is revoked.
    with pytest.raises(AuthenticationError):
        await service.refresh_session(
            refresh_token=outcome.refresh_token,
            ip_address="203.0.113.9",
            user_agent="TestBrowser/1.0",
        )
    assert any(e.event_type == "session.refresh_token_reused" for e in events.events)
    # The rotated token is dead too now — the whole family was revoked.
    with pytest.raises(AuthenticationError):
        await service.refresh_session(
            refresh_token=rotated.refresh_token,
            ip_address="203.0.113.1",
            user_agent="TestBrowser/1.0",
        )


async def test_new_device_login_is_flagged_suspicious_but_allowed() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    events = FakeLoginEventRecorder()
    service = _make_service(users=users, credentials=credentials, events=events)
    await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert events.events[0].suspicious is True
    # Same device/IP again is no longer suspicious.
    await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert events.events[-1].suspicious is False


async def test_sso_start_refuses_unconfigured_provider() -> None:
    service = _make_service(provider_configs={})
    with pytest.raises(ValidationError):
        await service.start_sso("google")


async def test_sso_start_and_finish_creates_and_links_user() -> None:
    users = FakeUserRepository()
    configs = {
        "google": ProviderConfig(
            provider="google",
            client_id="google-client-id",
            client_secret="google-secret",
            redirect_uri="http://localhost:3000/api/auth/sso/google/callback",
        )
    }
    service = _make_service(users=users, provider_configs=configs)
    assert service.list_sso_providers() == [{"provider": "google", "configured": True}]
    started = await service.start_sso("google")
    assert started.authorization_url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    outcome = await service.finish_sso(
        provider="google",
        code="auth-code-1",
        state="test-state",
        challenge_id=started.challenge_id,
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.user.email == "sso.user@example.com"
    assert outcome.refresh_token is not None
    # Second sign-in links to the same local user (no duplicate account).
    started2 = await service.start_sso("google")
    outcome2 = await service.finish_sso(
        provider="google",
        code="auth-code-1",
        state="test-state",
        challenge_id=started2.challenge_id,
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome2.user.id == outcome.user.id


async def test_sso_finish_rejects_wrong_state() -> None:
    configs = {
        "google": ProviderConfig(
            provider="google",
            client_id="google-client-id",
            client_secret="google-secret",
            redirect_uri="http://localhost:3000/api/auth/sso/google/callback",
        )
    }
    service = _make_service(provider_configs=configs)
    started = await service.start_sso("google")
    with pytest.raises(AuthenticationError):
        await service.finish_sso(
            provider="google",
            code="auth-code-1",
            state="tampered-state",
            challenge_id=started.challenge_id,
            ip_address="203.0.113.1",
            user_agent="TestBrowser/1.0",
        )


async def test_totp_cipher_requires_a_key() -> None:
    from auditmind_api.identity.infrastructure.totp_cipher import FernetTotpSecretCipher

    with pytest.raises(ValidationError):
        FernetTotpSecretCipher("")
    with pytest.raises(ValidationError):
        FernetTotpSecretCipher("not-a-fernet-key")
    from cryptography.fernet import Fernet

    cipher = FernetTotpSecretCipher(Fernet.generate_key().decode())
    assert cipher.decrypt(cipher.encrypt("JBSWY3DPEHPK3PXP")) == "JBSWY3DPEHPK3PXP"


# --- TOTP Fernet-key rotation (Wave D) -----------------------------------------------------


def test_totp_cipher_key_ring_round_trip_and_rotation() -> None:
    from cryptography.fernet import Fernet

    from auditmind_api.identity.infrastructure.totp_cipher import (
        FernetTotpSecretCipher,
        parse_key_ring,
    )

    k1 = Fernet.generate_key().decode()
    k2 = Fernet.generate_key().decode()
    assert parse_key_ring(f"k2:{k2},k1:{k1}") == [("k2", k2), ("k1", k1)]
    cipher = FernetTotpSecretCipher(key_ring=[("k2", k2), ("k1", k1)])
    assert cipher.current_key_id == "k2"
    assert cipher.key_ids == ("k2", "k1")
    token = cipher.encrypt("JBSWY3DPEHPK3PXP")
    assert token.startswith("v1.k2.")
    assert FernetTotpSecretCipher.key_id_of(token) == "k2"
    assert cipher.decrypt(token) == "JBSWY3DPEHPK3PXP"
    # A secret encrypted under the old key still decrypts while the old key is in the ring.
    old_token = FernetTotpSecretCipher(key_ring=[("k1", k1)]).encrypt("JBSWY3DPEHPK3PXP")
    assert old_token.startswith("v1.k1.")
    assert cipher.decrypt(old_token) == "JBSWY3DPEHPK3PXP"
    # After the old key is retired, the new token still works and the old one fails closed.
    retired = FernetTotpSecretCipher(key_ring=[("k2", k2)])
    assert retired.decrypt(token) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(ValidationError):
        retired.decrypt(old_token)
    # A pre-rotation bare token (no key id stamped) decrypts while its key is in the ring.
    bare = Fernet(k1.encode()).encrypt(b"JBSWY3DPEHPK3PXP").decode()
    assert FernetTotpSecretCipher.key_id_of(bare) is None
    assert cipher.decrypt(bare) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(ValidationError):
        retired.decrypt(bare)


def test_totp_cipher_parse_key_ring_rejects_bad_specs() -> None:
    from cryptography.fernet import Fernet

    from auditmind_api.identity.infrastructure.totp_cipher import (
        FernetTotpSecretCipher,
        parse_key_ring,
    )

    key = Fernet.generate_key().decode()
    with pytest.raises(ValidationError):
        parse_key_ring("")
    with pytest.raises(ValidationError):
        parse_key_ring("k1")
    with pytest.raises(ValidationError):
        parse_key_ring("k1:not-a-fernet-key")
    with pytest.raises(ValidationError):
        parse_key_ring(f"k1:{key},k1:{key}")
    with pytest.raises(ValidationError):
        FernetTotpSecretCipher(key_ring=[("k1", key), ("k1", key)])


def _current_totp_code(secret: str) -> str:
    from auditmind_api.identity.domain.totp import _hotp

    return _hotp(secret, int(datetime.now(UTC).timestamp() // 30))


async def _login_with_totp_code(service: AuthWaveService, *, email: str, code: str) -> None:
    outcome = await service.login_with_password(
        email=email,
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.mfa_required and outcome.challenge_id is not None
    await service.complete_mfa_login(
        challenge_id=outcome.challenge_id,
        code=code,
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )


async def test_totp_secret_decrypts_after_rotation_and_reencrypts_on_verify() -> None:
    from cryptography.fernet import Fernet

    from auditmind_api.identity.infrastructure.totp_cipher import FernetTotpSecretCipher

    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    totp_repo = FakeTotpRepository()
    k1 = Fernet.generate_key().decode()
    k2 = Fernet.generate_key().decode()
    old_service = _make_service(
        users=users,
        credentials=credentials,
        totp_repo=totp_repo,
        totp_cipher=FernetTotpSecretCipher(key_ring=[("k1", k1)]),
    )
    start = await old_service.start_totp_enrolment(user)
    await old_service.confirm_totp_enrolment(user_id=user.id, code=_current_totp_code(start.secret))
    assert (await totp_repo.get(user.id)).encryption_key_id == "k1"
    # Rotate: k2 is current, k1 retained. The user is flagged pending, then the next
    # successful login re-encrypts the secret under k2.
    rotated_service = _make_service(
        users=users,
        credentials=credentials,
        totp_repo=totp_repo,
        totp_cipher=FernetTotpSecretCipher(key_ring=[("k2", k2), ("k1", k1)]),
    )
    assert (await rotated_service.totp_status(user.id)).key_rotation_pending is True
    await _login_with_totp_code(
        rotated_service, email=user.email, code=_current_totp_code(start.secret)
    )
    enrolment = await totp_repo.get(user.id)
    assert enrolment is not None
    assert enrolment.encryption_key_id == "k2"
    assert enrolment.encrypted_secret.startswith("v1.k2.")
    assert (await rotated_service.totp_status(user.id)).key_rotation_pending is False
    # Retire k1 entirely: the re-encrypted secret still verifies.
    retired_service = _make_service(
        users=users,
        credentials=credentials,
        totp_repo=totp_repo,
        totp_cipher=FernetTotpSecretCipher(key_ring=[("k2", k2)]),
    )
    await _login_with_totp_code(
        retired_service, email=user.email, code=_current_totp_code(start.secret)
    )


async def test_totp_legacy_unprefixed_secret_survives_rotation() -> None:
    from cryptography.fernet import Fernet

    from auditmind_api.identity.infrastructure.totp_cipher import FernetTotpSecretCipher

    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    totp_repo = FakeTotpRepository()
    k_old = Fernet.generate_key().decode()
    k_new = Fernet.generate_key().decode()
    secret = "JBSWY3DPEHPK3PXP"
    # A pre-Wave-D row: a bare Fernet token, no key id stamped.
    bare = Fernet(k_old.encode()).encrypt(secret.encode()).decode()
    totp_repo._enrolments[user.id] = TotpEnrollment(
        user_id=user.id, encrypted_secret=bare, verified=True, encryption_key_id=None
    )
    service = _make_service(
        users=users,
        credentials=credentials,
        totp_repo=totp_repo,
        totp_cipher=FernetTotpSecretCipher(key_ring=[("k202612", k_new), ("k202501", k_old)]),
    )
    assert (await service.totp_status(user.id)).key_rotation_pending is True
    await _login_with_totp_code(service, email=user.email, code=_current_totp_code(secret))
    enrolment = await totp_repo.get(user.id)
    assert enrolment is not None
    assert enrolment.encryption_key_id == "k202612"
    assert enrolment.encrypted_secret.startswith("v1.k202612.")


async def test_totp_forced_reenrolment_resets_and_allows_reenrolment() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    events = FakeLoginEventRecorder()
    service = _make_service(users=users, credentials=credentials, events=events)
    await _enable_totp(service, user)
    assert (await service.totp_status(user.id)).enabled
    await service.force_totp_reenrolment(
        user_id=user.id,
        password="correct-password",
        reason="old key lost with decommissioned vault",
    )
    status = await service.totp_status(user.id)
    assert status.enabled is False
    assert status.recovery_codes_remaining == 0
    assert any(
        e.event_type == "mfa.totp.forced_reenrolment"
        and e.detail.get("reason") == "old key lost with decommissioned vault"
        for e in events.events
    )
    # The user must — and can — enrol a fresh authenticator app afterwards.
    start = await service.start_totp_enrolment(user)
    assert start.secret
    await service.confirm_totp_enrolment(user_id=user.id, code=_current_totp_code(start.secret))
    assert (await service.totp_status(user.id)).enabled


async def test_totp_forced_reenrolment_refuses_without_password_or_reason() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    service = _make_service(users=users, credentials=credentials)
    await _enable_totp(service, user)
    with pytest.raises(AuthenticationError):
        await service.force_totp_reenrolment(
            user_id=user.id, password="wrong-password", reason="old key lost"
        )
    with pytest.raises(ValidationError):
        await service.force_totp_reenrolment(
            user_id=user.id, password="correct-password", reason="  "
        )
    # A failed attempt leaves the enrolment intact — never silently lock the user out.
    assert (await service.totp_status(user.id)).enabled


async def test_totp_forced_reenrolment_needs_an_enrolment_and_a_password() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    service = _make_service(users=users)
    with pytest.raises(ValidationError):
        await service.force_totp_reenrolment(
            user_id=user.id, password="correct-password", reason="old key lost"
        )
    credentials = FakeCredentialRepository()  # no password hash for this user
    service = _make_service(users=users, credentials=credentials)
    await _enable_totp(service, user)
    with pytest.raises(ValidationError, match="no password"):
        await service.force_totp_reenrolment(
            user_id=user.id, password="correct-password", reason="old key lost"
        )


async def test_session_revoke_and_list() -> None:
    users = FakeUserRepository()
    user = _make_user()
    users.add(user)
    credentials = FakeCredentialRepository()
    credentials._hashes[user.id] = "hashed:correct-password"
    service = _make_service(users=users, credentials=credentials)
    outcome = await service.login_with_password(
        email="jane@example.com",
        password="correct-password",
        ip_address="203.0.113.1",
        user_agent="TestBrowser/1.0",
    )
    assert outcome.session is not None
    sessions = await service.list_sessions(user.id)
    assert len(sessions) == 1
    await service.revoke_session(user_id=user.id, session_id=sessions[0].id)
    with pytest.raises(AuthenticationError):
        await service.refresh_session(
            refresh_token=outcome.refresh_token,  # type: ignore[arg-type]
            ip_address="203.0.113.1",
            user_agent="TestBrowser/1.0",
        )
