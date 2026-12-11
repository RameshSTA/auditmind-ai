"""Application configuration for the Agent Orchestration service.

Every setting is read from environment variables only — never hardcoded, never read from an ad hoc
config file. This mirrors ``apps/api``'s ``shared/settings.py`` exactly (same ``AGENT_`` prefix
convention, same frozen singleton), because this service holds itself to the same configuration
discipline even though it is a separate deployable (ADR-001).

One value is deliberately *not* modelled here: ``AGENT_LLM_API_KEY``. LiteLLM reads that variable
directly from the process environment when it makes a model call (the gateway owns provider
credentials, not application code), so surfacing it through ``Settings`` would be a second,
redundant source of truth for a secret. ``llm_provider_configured`` below reports whether it is
present without this module ever reading, storing, or logging the key itself. The same applies
to Key Vault: the vault may hold the LLM key and the deployment injects it into the container
environment — this service never reads it through ``Settings``.

A secret's *value* may come from Azure Key Vault when ``AGENT_AZURE_KEY_VAULT_URL`` is set (see
``shared/secrets.py``); every other setting is read from environment variables only.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process-wide configuration, prefixed ``AGENT_`` in the environment.

    Example: ``AGENT_DATABASE_HOST=postgres`` sets ``database_host``.
    """

    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        env_file=None,
        extra="ignore",
        frozen=True,
    )

    environment: str = Field(
        default="dev",
        description="Deployment environment: dev | staging | prod.",
    )
    log_level: str = Field(default="INFO", description="Python logging level name.")

    # --- Entra ID / OIDC ---
    # A caller reaching this service already authenticated once against apps/api's identity
    # context — this is the same platform-wide Entra tenant, validated the same way, deliberately
    # not a second identity provider. Kept as this service's own settings (``AGENT_ENTRA_*``, not
    # imported from apps/api) because the two are separate deployables (ADR-001) that must be
    # independently configurable and independently deployable.
    entra_tenant_id: str = Field(default="")
    entra_client_id: str = Field(default="", description="This service's expected JWT audience.")
    entra_issuer: str = Field(default="")
    entra_jwks_uri: str = Field(default="")
    jwt_leeway_seconds: int = Field(default=30, ge=0, le=300)

    # --- Database (agent schema) ---
    # This service owns the `agent` schema (agent.runs / checkpoints / hitl_interrupts) but shares
    # the same physical Postgres instance as apps/api — the two are one database with several
    # schemas, not two databases. It connects as the same least-privilege `auditmind_app` role,
    # which this service's own migration grants access to the `agent` schema.
    database_host: str = Field(default="localhost")
    database_port: int = Field(default=5432)
    database_name: str = Field(default="auditmind")
    database_app_user: str = Field(
        default="auditmind_app",
        description="Least-privilege role the service connects as — never the migration/admin "
        "role, so RLS policies on agent.* actually apply.",
    )
    database_app_password: str = Field(default="")

    # --- Secrets (Phase 6) ---
    # Bootstrap value for Key Vault resolution (a vault URL is not itself a
    # secret). When set, `get_settings()` asks the vault for the secrets in
    # `VAULT_SECRET_MAPPING` and prefers any value it finds over the
    # environment value; unset means env only and the Azure SDK is never
    # imported.
    azure_key_vault_url: str | None = Field(
        default=None,
        description="Azure Key Vault URL (e.g. https://auditmind-kv.vault.azure.net/).",
    )

    # --- Observability (Phase 0) ---
    # OTLP gRPC endpoint of the Collector every service pushes traces/metrics
    # to — the same collector `apps/api` reports to, so one trace can span a
    # BFF call into the API and then into this service. Unreachable in dev
    # without docker-compose's `otel-collector` service running; exporters
    # batch/retry in the background rather than failing requests.
    otel_exporter_endpoint: str = Field(default="localhost:4317")

    # --- LiteLLM gateway / model routing ---
    litellm_config_path: str = Field(
        default="./config/litellm.yaml",
        description="Path to the LiteLLM router config (config/litellm.yaml) — the declarative "
        "model list and routing policy. Read at startup by the gateway adapter, never inlined in "
        "code, so a model or provider change is a config edit, not a code change.",
    )
    default_model: str = Field(
        default="audit-primary",
        description="The LiteLLM model *alias* (a name from litellm.yaml's model_list, not a raw "
        "provider model id) that agent nodes route to unless a node overrides it.",
    )

    # --- Vision second reader (Wave 7 contract, Wave 8 endpoint) ---
    # Off by default: no provider keys exist in this environment, and a
    # vision read without a configured provider must fail closed with a
    # clear 503, never a fabricated reading. When enabled, POST
    # /v1/vision/second-read serves the Wave 7 gateway contract
    # (``audit-long-doc`` first, ``audit-primary`` as fallback).
    vision_enabled: bool = Field(
        default=False,
        description="Whether POST /v1/vision/second-read may call a vision model. "
        "Disabled serves a 503 naming this flag; it never fabricates a reading.",
    )

    # --- RAG tool client ---
    core_api_base_url: str = Field(
        default="http://localhost:8000",
        description="Base URL of apps/api — where the RAG tool client (infrastructure/"
        "api_client.py) sends hybrid_search/submit_finding_draft calls, forwarding the caller's "
        "own bearer token so apps/api's RLS/engagement-membership checks are what actually "
        "enforce access, same as every other caller of that API.",
    )

    # --- Rate limiting (Phase 0) ---
    # Per-minute budgets for the three buckets `shared/rate_limit.py` enforces.
    # Same defaults as apps/api — one platform, one abuse posture.
    rate_limit_per_user_per_minute: int = Field(default=300, ge=1)
    rate_limit_per_engagement_per_minute: int = Field(default=1200, ge=1)
    rate_limit_per_ip_per_minute: int = Field(default=600, ge=1)
    rate_limit_enabled: bool = Field(default=True)
    experimental_features_enabled: bool = Field(
        default=False,
        description=(
            "Exposes skill packs, hooks, reasoning compaction and subagent routes. Off by "
            "default; the code stays, the routes answer 404."
        ),
    )
    # "memory" is per-process; "redis" shares the budget across replicas (needs redis_url).
    rate_limit_backend: Literal["memory", "redis"] = Field(default="memory")
    redis_url: str = Field(default="")

    # --- Graph execution bounds ---
    max_replans: int = Field(
        default=2,
        ge=0,
        le=10,
        description="Bounded re-plan ceiling: after this many evaluation-driven re-plans, the run "
        "terminates as 'cannot conclude' rather than looping forever.",
    )

    @property
    def is_production(self) -> bool:
        return self.environment == "prod"

    @property
    def database_url(self) -> str:
        """An asyncpg-driver SQLAlchemy URL for the least-privilege application role."""
        return (
            f"postgresql+asyncpg://{self.database_app_user}:{self.database_app_password}"
            f"@{self.database_host}:{self.database_port}/{self.database_name}"
        )

    @property
    def dev_auth_enabled(self) -> bool:
        """Whether the BFF's dev-auth stand-in is switched on.

        Reads the platform-wide ``AUDITMIND_DEV_AUTH`` variable (not an
        ``AGENT_``-prefixed one — the flag belongs to the BFF, this service
        only needs to know it is on so it can refuse to start outside dev).
        Same presence-only pattern as ``llm_provider_configured`` below.
        """
        return os.environ.get("AUDITMIND_DEV_AUTH") == "1"

    @property
    def llm_provider_configured(self) -> bool:
        """Whether an LLM provider API key is present in the environment for LiteLLM to use.

        Reads ``AGENT_LLM_API_KEY`` presence only — never its value — so this can be logged and
        returned from a health endpoint safely. When ``False``, the graph still builds and every
        non-LLM node still runs; the first node that actually calls a model raises a clear, typed
        ``LlmProviderNotConfiguredError`` (see infrastructure/llm_client.py) instead of a raw
        provider authentication error.
        """
        return bool(os.environ.get("AGENT_LLM_API_KEY"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide cached settings singleton.

    Cached because ``Settings()`` re-reads and re-validates every environment variable on
    construction — paid once per process, not once per request. Tests that need different settings
    construct ``Settings(...)`` directly, or call ``get_settings.cache_clear()`` first.

    When ``AGENT_AZURE_KEY_VAULT_URL`` is set, secret values found in the vault override their
    environment values (see ``shared/secrets.py``) — consulted once, here, before the frozen
    ``Settings`` is built.
    """
    from agent_orchestrator.shared.secrets import resolve_secret_overrides

    overrides = resolve_secret_overrides(
        vault_url=os.environ.get("AGENT_AZURE_KEY_VAULT_URL"),
        mapping=VAULT_SECRET_MAPPING,
    )
    # mypy --strict cannot check `**dict[str, str]` against the constructor
    # signature, so widen to `dict[str, Any]` — the keys are still exactly
    # the Settings field names in VAULT_SECRET_MAPPING.
    overrides_as_kwargs: dict[str, Any] = dict(overrides)
    return Settings(**overrides_as_kwargs)


#: Settings field -> Key Vault secret name. The LLM key is deliberately
#: absent: LiteLLM reads ``AGENT_LLM_API_KEY`` from the process environment
#: directly, and the deployment injects it from the vault into the container
#: environment rather than routing it through ``Settings``.
VAULT_SECRET_MAPPING: dict[str, str] = {
    "database_app_password": "database-app-password",
}


def validate_startup_configuration(settings: Settings) -> None:
    """Fails startup when the dev-auth stand-in is enabled outside local dev.

    Same two tripwires as ``apps/api``'s identically-named function (see its
    docstring): ``AUDITMIND_DEV_AUTH=1`` outside dev, or a JWKS URI pointing
    at the BFF's ``/api/dev-auth/jwks.json`` outside dev. Raises
    ``RuntimeError`` — a process that refuses to start is safer than one that
    silently serves dev-auth traffic in staging/prod.
    """
    if settings.dev_auth_enabled and settings.environment != "dev":
        raise RuntimeError(
            "AUDITMIND_DEV_AUTH=1 is only allowed when AGENT_ENVIRONMENT=dev; "
            f"refusing to start with environment={settings.environment!r}. In a real "
            "deployment the OIDC/Entra BFF flow replaces dev-auth entirely."
        )
    if "dev-auth" in settings.entra_jwks_uri and settings.environment != "dev":
        raise RuntimeError(
            "AGENT_ENTRA_JWKS_URI points at the dev-auth JWKS stand-in "
            f"({settings.entra_jwks_uri!r}) while environment={settings.environment!r}; "
            "refusing to start. Point the JWKS URI at the real Entra tenant outside dev."
        )
