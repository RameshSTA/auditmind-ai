"""Attestation trust policy for WebAuthn registration.

The ceremony verifier (``infrastructure/webauthn.py``) proves a passkey is *genuine* — the
attestation signature verifies, the challenge/origin/rpIdHash match — but genuineness is not
the same as *trust in the authenticator's hardware certification*. That second question is
answered here, against an operator-configured trust store of attestation root certificates
(the roots published by authenticator vendors / the FIDO Metadata Service).

Policy knobs (all from settings, see ``shared/settings.py``):

* ``allow_none`` — whether ``fmt`` ``"none"`` (no attestation statement at all) is accepted.
  Platform authenticators (Touch ID / Face ID / Windows Hello) and most security keys
  register with ``"none"`` when the relying party requests ``attestation: "none"`` — that is
  the default request, so ``allow_none`` defaults to ``True``. Turning it off means every
  registration must carry a real attestation statement.
* ``require_trusted_root`` — when ``True``, a ``packed`` attestation that carries an ``x5c``
  certificate chain must chain to a root in the trust store, and self-attestation (no ``x5c``)
  is rejected outright. When ``False`` (the default), the existing behaviour holds: the leaf
  certificate's own key and expiry are checked, but the root is not — attestation stays a
  liveness/integrity check, not a hardware-certification check.
* ``trusted_roots`` — DER-encoded root certificates, loaded from a PEM bundle file
  (``AUDITMIND_WEBAUTHN_ATTESTATION_ROOTS_PATH``). Empty means "no roots configured": with
  ``require_trusted_root=True`` and no roots, *every* ``packed``/``x5c`` registration is
  rejected — a fail-closed configuration mistake is loud, never silently permissive.

What this means for common authenticators:

* Platform authenticators (Touch ID, Face ID, Windows Hello, Android) — register with
  ``"none"`` under the default request, so they are unaffected by the trust store and keep
  working as long as ``allow_none`` stays on. If an operator turns ``allow_none`` off, these
  stop registering until the request asks for ``"direct"`` attestation (the verifier's
  ``attestation_preference`` switches to ``"direct"`` automatically when
  ``require_trusted_root`` is on) — and platform authenticators that cannot produce a
  statement will then fail registration with a clear error instead of silently registering.
* Security keys (e.g. a FIDO2 key with ``packed`` + ``x5c``) — the chain is verified
  end-to-end (each certificate signed by the next, validity windows checked, terminal
  certificate rooted in the trust store). A key whose vendor root is not in the store is
  rejected with ``"attestation certificate chain is not rooted in a trusted attestation
  root"`` — never silently accepted.
* Self-attestation (``packed`` without ``x5c`` — the signature verifies under the credential's
  own key) — proves possession of the credential key, nothing about the hardware. Allowed
  unless ``require_trusted_root`` is on, in which case it is rejected with a clear error.

This module is pure verification config + ``cryptography`` — no I/O except the explicit
``load_trust_policy`` file read, no database, no framework.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.x509 import load_der_x509_certificate, load_pem_x509_certificate

from auditmind_api.shared.errors import AuthenticationError

__all__ = ["AttestationTrustPolicy", "load_trust_policy"]

_PEM_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.DOTALL)


def _fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def _verify_cert_signature(*, child: Any, issuer_public_key: Any) -> None:
    """Verifies ``child`` was signed by ``issuer_public_key``. Raises
    :class:`AuthenticationError` on any failure — a bad chain link is an attestation failure,
    never a 500."""
    try:
        if isinstance(issuer_public_key, rsa.RSAPublicKey):
            issuer_public_key.verify(
                child.signature,
                child.tbs_certificate_bytes,
                padding.PKCS1v15(),
                child.signature_hash_algorithm,
            )
        elif isinstance(issuer_public_key, ec.EllipticCurvePublicKey):
            issuer_public_key.verify(
                child.signature,
                child.tbs_certificate_bytes,
                ec.ECDSA(child.signature_hash_algorithm),
            )
        elif isinstance(issuer_public_key, ed25519.Ed25519PublicKey):
            issuer_public_key.verify(child.signature, child.tbs_certificate_bytes)
        else:
            raise AuthenticationError(
                "Attestation certificate chain uses an unsupported public-key type."
            )
    except InvalidSignature as exc:
        raise AuthenticationError(
            "Attestation certificate chain signature could not be verified."
        ) from exc
    except (ValueError, TypeError) as exc:
        raise AuthenticationError(
            "Attestation certificate chain signature could not be verified."
        ) from exc


@dataclass(frozen=True)
class AttestationTrustPolicy:
    """The operator's attestation policy. The default is the historical behaviour (``"none"``
    allowed, no trusted-root requirement) so existing deployments and the test authenticator
    keep working; a deployment that wants hardware-certification checks turns
    ``require_trusted_root`` on and supplies roots."""

    allow_none: bool = True
    require_trusted_root: bool = False
    trusted_roots: tuple[bytes, ...] = ()

    @property
    def attestation_preference(self) -> str:
        """What the registration ceremony should request: ``"direct"`` when a trusted root is
        required (the client must send the full attestation statement for the server to check),
        ``"none"`` otherwise."""
        return "direct" if self.require_trusted_root else "none"

    def is_trusted_root(self, cert_der: bytes) -> bool:
        wanted = _fingerprint(cert_der)
        return any(_fingerprint(root) == wanted for root in self.trusted_roots)

    def check_none_allowed(self) -> None:
        if not self.allow_none:
            raise AuthenticationError(
                "Attestation format 'none' is not accepted by this deployment's "
                "attestation policy — register with an authenticator that provides "
                "attestation, or ask the operator to allow 'none'."
            )

    def check_self_attestation_allowed(self) -> None:
        if self.require_trusted_root:
            raise AuthenticationError(
                "Self-attestation is not accepted when a trusted attestation root is "
                "required — this authenticator did not provide a certificate chain "
                "rooted in a trusted attestation root."
            )

    def verify_chain(self, chain_der: list[bytes]) -> None:
        """Verifies an ``x5c`` chain (leaf first) against the trust store.

        Every certificate's validity window is checked, every link's signature is verified
        against the next certificate's key, each child's issuer name must match the next
        certificate's subject, and the terminal certificate must be — or be issued by — a
        trusted root. Raises :class:`AuthenticationError` with a specific reason on any
        failure; returns ``None`` only when the chain is trusted.
        """
        if not chain_der:
            raise AuthenticationError("Attestation certificate chain is empty.")
        if not self.trusted_roots:
            raise AuthenticationError(
                "Attestation certificate chain cannot be trusted: no attestation roots "
                "are configured for this deployment."
            )
        now = datetime.now(UTC)
        certs: list[Any] = []
        for der in chain_der:
            try:
                certs.append(load_der_x509_certificate(der))
            except ValueError as exc:
                raise AuthenticationError("Attestation certificate is not valid DER.") from exc
        for cert in certs:
            if not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
                raise AuthenticationError(
                    "Attestation certificate in the chain is expired or not yet valid."
                )
        for child, parent in zip(certs, certs[1:], strict=False):
            if child.issuer != parent.subject:
                raise AuthenticationError(
                    "Attestation certificate chain is broken: a certificate's issuer "
                    "does not match the next certificate's subject."
                )
            _verify_cert_signature(child=child, issuer_public_key=parent.public_key())
        terminal = certs[-1]
        terminal_der = chain_der[-1]
        if self.is_trusted_root(terminal_der):
            if terminal.issuer == terminal.subject:
                # Self-signed terminal root that is in the store: verify its self-signature.
                _verify_cert_signature(child=terminal, issuer_public_key=terminal.public_key())
            return
        # Terminal is an intermediate: some trusted root must have issued it.
        for root_der in self.trusted_roots:
            root = load_der_x509_certificate(root_der)
            if terminal.issuer != root.subject:
                continue
            try:
                _verify_cert_signature(child=terminal, issuer_public_key=root.public_key())
            except AuthenticationError:
                continue
            return
        raise AuthenticationError(
            "Attestation certificate chain is not rooted in a trusted attestation root."
        )


def load_pem_bundle(pem_text: str) -> tuple[bytes, ...]:
    """Parses a PEM bundle into DER-encoded certificates. Raises ``ValueError`` when the text
    holds no parseable certificate — a misconfigured bundle must fail loudly at startup, not
    silently leave the store empty."""
    der_certs: list[bytes] = []
    for block in _PEM_CERT_RE.findall(pem_text):
        try:
            cert = load_pem_x509_certificate(block.encode("utf-8"))
        except ValueError as exc:
            raise ValueError(
                "Attestation roots bundle contains a block that is not a valid PEM " "certificate."
            ) from exc
        der_certs.append(cert.public_bytes(serialization.Encoding.DER))
    if not der_certs:
        raise ValueError("Attestation roots bundle contains no PEM certificates.")
    return tuple(der_certs)


def load_trust_policy(
    *,
    allow_none: bool,
    require_trusted_root: bool,
    roots_path: str | None,
) -> AttestationTrustPolicy:
    """Builds the policy from settings values. Reads the PEM bundle file only when a path is
    configured; a missing or malformed bundle raises ``ValueError`` (the caller turns that
    into a startup failure)."""
    roots: tuple[bytes, ...] = ()
    if roots_path:
        try:
            pem_text = Path(roots_path).read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(
                f"Attestation roots file {roots_path!r} could not be read: {exc}."
            ) from exc
        roots = load_pem_bundle(pem_text)
    return AttestationTrustPolicy(
        allow_none=allow_none,
        require_trusted_root=require_trusted_root,
        trusted_roots=roots,
    )
