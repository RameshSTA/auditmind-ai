"""Phase 6 — secrets manager (agent-orchestrator mirror of apps/api's
``shared/secrets.py``). The two services are separate deployables, so each
carries its own copy; the tests mirror too, so a drift in either copy fails
in its own service's suite."""

from __future__ import annotations

import pytest

from agent_orchestrator.shared.secrets import (
    EnvSecretStore,
    resolve_secret_overrides,
)


def test_env_secret_store_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_DATABASE_APP_PASSWORD", "env-pw")
    assert EnvSecretStore().get_secret("AGENT_DATABASE_APP_PASSWORD") == "env-pw"
    assert EnvSecretStore().get_secret("AGENT_NO_SUCH_SECRET") is None


def test_no_vault_url_means_no_vault_lookup() -> None:
    class ExplodingStore:
        def get_secret(self, name: str) -> str | None:
            raise AssertionError("vault must not be consulted without a URL")

    assert (
        resolve_secret_overrides(
            vault_url=None,
            mapping={"database_app_password": "database-app-password"},
            store=ExplodingStore(),  # type: ignore[arg-type]
        )
        == {}
    )


def test_vault_values_override_and_missing_fall_back() -> None:
    class FakeStore:
        def get_secret(self, name: str) -> str | None:
            return {"database-app-password": "vault-db-pw"}.get(name)

    assert resolve_secret_overrides(
        vault_url="https://auditmind-kv.vault.azure.net/",
        mapping={"database_app_password": "database-app-password"},
        store=FakeStore(),
    ) == {"database_app_password": "vault-db-pw"}


def test_get_settings_prefers_vault_values(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_orchestrator.shared.secrets as secrets_module
    import agent_orchestrator.shared.settings as settings_module

    monkeypatch.setenv("AGENT_AZURE_KEY_VAULT_URL", "https://kv.vault.azure.net/")
    monkeypatch.setenv("AGENT_DATABASE_APP_PASSWORD", "env-pw")
    monkeypatch.setattr(
        secrets_module,
        "resolve_secret_overrides",
        lambda *, vault_url, mapping, store=None: {"database_app_password": "vault-pw"},
    )
    settings_module.get_settings.cache_clear()
    try:
        settings = settings_module.get_settings()
        assert settings.database_app_password == "vault-pw"
        assert settings.azure_key_vault_url == "https://kv.vault.azure.net/"
    finally:
        settings_module.get_settings.cache_clear()
