"""Fernet encryption for QuickBooks / MYOB OAuth2 tokens at rest.

Access and refresh tokens must be recoverable (the server presents them to
the provider on every sync), so hashing is not an option — they are
encrypted with a Fernet key that lives outside the database
(``AUDITMIND_QUICKBOOKS_TOKEN_ENCRYPTION_KEY`` /
``AUDITMIND_MYOB_TOKEN_ENCRYPTION_KEY``, or the Key Vault secrets of the
same purpose). The cipher is an infrastructure adapter: the application
layer only ever asks it to encrypt or decrypt, and the service refuses to
connect at all when no cipher is wired — a token must never be stored in
the clear because a key was forgotten. Same rule and same shape as the
Xero / TOTP ciphers.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from auditmind_api.accounting_sync.domain.entities import Provider
from auditmind_api.shared.errors import ValidationError


class FernetAccountingTokenCipher:
    """Encrypts/decrypts provider tokens with a Fernet key from settings."""

    def __init__(self, key: str, *, provider: Provider) -> None:
        self._provider = provider
        if not key:
            env_var = (
                "AUDITMIND_QUICKBOOKS_TOKEN_ENCRYPTION_KEY"
                if provider is Provider.QUICKBOOKS
                else "AUDITMIND_MYOB_TOKEN_ENCRYPTION_KEY"
            )
            raise ValidationError(
                f"{provider.value} connect needs {env_var} to be set — "
                "tokens must never be stored unencrypted."
            )
        try:
            self._fernet = Fernet(key.encode("utf-8"))
        except (ValueError, TypeError) as exc:
            env_var = (
                "AUDITMIND_QUICKBOOKS_TOKEN_ENCRYPTION_KEY"
                if provider is Provider.QUICKBOOKS
                else "AUDITMIND_MYOB_TOKEN_ENCRYPTION_KEY"
            )
            raise ValidationError(
                f"{env_var} is not a valid Fernet key. Generate one with: "
                'python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            ) from exc

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ValidationError(
                f"Stored {self._provider.value} token could not be decrypted."
            ) from exc
