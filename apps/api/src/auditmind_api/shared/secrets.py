"""Secret resolution: environment variables by default, Azure Key Vault when
configured.

The rule is deliberately narrow: a secret's *value* may come from Key Vault,
but its *name* and the decision of which secrets exist stay in code.
``get_settings()`` reads ``azure_key_vault_url`` from the environment first
(the bootstrap value — a vault URL is not itself a secret), then asks the
vault for each named secret; a secret the vault does not hold falls back to
its environment value, so a partial vault migration never breaks a working
deployment.

The Azure SDK is imported lazily inside ``AzureKeyVaultSecretStore`` — a
deployment without a vault never imports it, and the unit tests never need
it. Key Vault secret names allow only alphanumerics and dashes, so the
mapping from settings field (``database_app_password``) to vault secret name
(``database-app-password``) is explicit in ``resolve_secret_overrides``'s
caller, never guessed by replacing characters.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from typing import Protocol


class SecretStore(Protocol):
    """One secret lookup. ``None`` means 'this store does not hold it' —
    never an error — so callers can fall through to the next source."""

    def get_secret(self, name: str) -> str | None: ...


class EnvSecretStore:
    """The default store: plain process environment. Kept as an explicit
    store (rather than inlined ``os.environ`` reads) so the resolution order
    is one readable place and tests can substitute a fake."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = env if env is not None else os.environ

    def get_secret(self, name: str) -> str | None:
        return self._env.get(name)


class AzureKeyVaultSecretStore:
    """Reads secrets from one Azure Key Vault with the process's managed
    identity (``DefaultAzureCredential`` — managed identity in Azure, Azure
    CLI / environment credentials locally). The SDK import is deferred to
    construction so a vault-less deployment never imports it."""

    def __init__(self, vault_url: str, client: object | None = None) -> None:
        if client is not None:
            self._client = client
            return
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient

        self._client = SecretClient(vault_url=vault_url, credential=DefaultAzureCredential())

    def get_secret(self, name: str) -> str | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            # `self._client` is `object` (a real SecretClient or a test fake),
            # so the attribute access is untyped: bind the result to a
            # declared type instead of returning the Any directly.
            secret = self._client.get_secret(name)  # type: ignore[attr-defined]
            value: str | None = secret.value
            return value
        except ResourceNotFoundError:
            return None


def resolve_secret_overrides(
    *,
    vault_url: str | None,
    mapping: Mapping[str, str],
    store: SecretStore | None = None,
) -> dict[str, str]:
    """Returns ``{settings field: vault value}`` for every mapped secret the
    vault actually holds. Empty when no vault is configured — the caller then
    just constructs ``Settings()`` from the environment as before. A secret
    missing from the vault is silently skipped (env fallback); an auth or
    connectivity failure propagates, because a vault that cannot be reached
    is a startup failure, not a reason to silently run on stale env values.
    """
    if not vault_url:
        return {}
    vault: SecretStore = store or AzureKeyVaultSecretStore(vault_url)
    overrides: dict[str, str] = {}
    for field_name, vault_name in mapping.items():
        value = vault.get_secret(vault_name)
        if value is not None:
            overrides[field_name] = value
    return overrides


def secret_names(mapping: Mapping[str, str]) -> Iterable[str]:
    """The vault secret names a deployment must hold for a full vault-only
    configuration — used by docs and by the IaC, never at runtime."""
    return mapping.values()
