"""OIDC / OAuth2 authorization-code + PKCE client for Google and Microsoft sign-in.

This is the real code path — not a stub: discovery (``/.well-known/openid-configuration``),
authorization URL with PKCE (S256), ``state`` + ``nonce`` bound to a server-side challenge row,
code exchange, and ID-token verification against the provider's JWKS (signature, issuer,
audience, expiry, nonce) using the same ``shared/auth.py`` validator the API already trusts
for Entra access tokens.

What this module cannot do, by design: create the provider app registrations. Until the user
creates them (see ``docs/engineering/PHASE1_AUTH.md`` for the exact steps) the providers report
``configured: false`` and the login buttons stay disabled — the code refuses to start a flow
for an unconfigured provider rather than failing halfway through it.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Any

import httpx

from auditmind_api.identity.domain.auth_entities import (
    AuthorizationRequest,
    ProviderConfig,
    VerifiedIdentity,
)
from auditmind_api.shared.auth import JWKSClient, decode_and_validate_token
from auditmind_api.shared.errors import AuthenticationError, ValidationError

# The scopes the authorization request asks for: OpenID Connect identity only. No mailbox,
# calendar, or directory scopes — sign-in needs a stable subject, a name, and an email, nothing
# more. Microsoft needs no extra scope for the same claims; ``openid profile email`` covers both.
OIDC_SCOPES = "openid profile email"


def _pkce_pair() -> tuple[str, str]:
    """PKCE (RFC 7636): a high-entropy verifier and its S256 challenge."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return verifier, challenge


class OidcClient:
    """HTTP client for one provider's OIDC endpoints. Constructed per provider per flow (the
    discovery document and JWKS are cached inside ``JWKSClient`` per process via the app state
    in production; here the client is deliberately small so tests can substitute a fake)."""

    def __init__(
        self, config: ProviderConfig, *, http_client: httpx.AsyncClient | None = None
    ) -> None:
        self._config = config
        self._http_client = http_client

    async def _get_json(self, url: str) -> dict[str, Any]:
        if self._http_client is not None:
            response = await self._http_client.get(url)
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise AuthenticationError("Identity provider returned an unexpected response.")
        return data

    async def discover(self) -> dict[str, Any]:
        """Fetches the provider's discovery document (authorization + token + JWKS endpoints)."""
        return await self._get_json(self._config.discovery_url)

    def build_authorization_request(self, *, authorization_endpoint: str) -> AuthorizationRequest:
        """Builds the URL the browser is redirected to, plus the ``state``/``nonce``/PKCE values
        the callback must present back. The caller stores ``state``, ``nonce`` and
        ``code_verifier`` server-side (challenge store) before redirecting — they are never
        trusted from the browser alone."""
        if not self._config.configured:
            raise ValidationError(
                f"{self._config.provider} sign-in is not configured for this deployment."
            )
        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        params = {
            "client_id": self._config.client_id,
            "response_type": "code",
            "scope": OIDC_SCOPES,
            "redirect_uri": self._config.redirect_uri,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        query = "&".join(f"{k}={httpx.QueryParams({k: v})[k]}" for k, v in params.items())
        return AuthorizationRequest(
            authorization_url=f"{authorization_endpoint}?{query}",
            state=state,
            nonce=nonce,
            code_verifier=verifier,
        )

    async def exchange_code(
        self,
        *,
        token_endpoint: str,
        code: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        """Exchanges the authorization code for tokens (PKCE verifier included)."""
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._config.redirect_uri,
            "client_id": self._config.client_id,
            "client_secret": self._config.client_secret,
            "code_verifier": code_verifier,
        }
        if self._http_client is not None:
            response = await self._http_client.post(token_endpoint, data=payload)
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(token_endpoint, data=payload)
        if response.status_code != 200:
            raise AuthenticationError("Identity provider rejected the authorization code.")
        data = response.json()
        if not isinstance(data, dict) or "id_token" not in data:
            raise AuthenticationError("Identity provider did not return an ID token.")
        return data

    async def verify_id_token(
        self, *, id_token: str, jwks_uri: str, expected_nonce: str
    ) -> VerifiedIdentity:
        """Verifies the ID token: signature against the provider JWKS, issuer, audience
        (this registration's client id), expiry, and the ``nonce`` bound at authorization time.
        A token that fails any of these is rejected outright."""
        jwks_client = JWKSClient(jwks_uri=jwks_uri)
        from jose import jwt as jose_jwt  # local import: only the header parse is needed here
        from jose.exceptions import JWTError

        try:
            header = jose_jwt.get_unverified_header(id_token)
        except JWTError as exc:
            raise AuthenticationError("ID token header could not be parsed.") from exc
        kid = header.get("kid")
        if not kid:
            raise AuthenticationError("ID token header is missing a key id.")
        signing_key = await jwks_client.get_signing_key(kid)
        claims = decode_and_validate_token(
            id_token,
            signing_key,
            audience=self._config.client_id,
            issuer=self._config.issuer,
            leeway_seconds=30,
        )
        if claims.get("nonce") != expected_nonce:
            raise AuthenticationError("ID token nonce does not match the authorization request.")
        subject = claims.get("sub")
        email = claims.get("email")
        if not isinstance(subject, str) or not subject:
            raise AuthenticationError("ID token is missing its subject.")
        if not isinstance(email, str) or not email or "@" not in email:
            raise AuthenticationError("ID token is missing a verified email address.")
        display_name = claims.get("name")
        return VerifiedIdentity(
            provider=self._config.provider,
            provider_subject=subject,
            email=email.strip().lower(),
            display_name=display_name if isinstance(display_name, str) and display_name else email,
        )
