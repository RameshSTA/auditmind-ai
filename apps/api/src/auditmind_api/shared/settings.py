"""Application configuration.

Every setting is read from environment variables only — never hardcoded, never read from an ad hoc
config file — except a secret's *value*, which may instead come from Azure Key Vault when
``AUDITMIND_AZURE_KEY_VAULT_URL`` is set (see ``shared/secrets.py``). This is the single place a
service reaches for configuration; nothing else in the codebase should call ``os.environ``
directly.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process-wide configuration, prefixed ``AUDITMIND_`` in the environment.

    Example: ``AUDITMIND_ENTRA_TENANT_ID=...`` sets ``entra_tenant_id``.
    """

    model_config = SettingsConfigDict(
        env_prefix="AUDITMIND_",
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
    entra_tenant_id: str = Field(
        default="",
        description="Azure Entra ID tenant id, used to derive the OIDC authority.",
    )
    entra_client_id: str = Field(
        default="",
        description="This API's app registration client id — the expected JWT audience.",
    )
    entra_issuer: str = Field(
        default="",
        description="Expected JWT issuer, e.g. https://login.microsoftonline.com/{tenant}/v2.0",
    )
    entra_jwks_uri: str = Field(
        default="",
        description="JWKS endpoint used to fetch signing keys for token validation.",
    )
    jwt_leeway_seconds: int = Field(
        default=30,
        ge=0,
        le=300,
        description="Clock-skew tolerance applied to exp/nbf validation.",
    )

    # --- Database ---
    database_host: str = Field(default="localhost")
    database_port: int = Field(default=5432)
    database_name: str = Field(default="auditmind")
    database_app_user: str = Field(
        default="auditmind_app",
        description="Least-privilege role the application connects as — never the migration/admin "
        "role, so RLS policies actually apply.",
    )
    database_app_password: str = Field(default="")

    # --- Knowledge Graph / Neo4j ---
    neo4j_uri: str = Field(
        default="bolt://localhost:7687",
        description="Bolt connection URI. Neo4j has no equivalent to Postgres's least-privilege "
        "app role + RLS story — every Cypher query this codebase issues must filter by "
        "engagement_id explicitly; see kg/infrastructure/neo4j_graph_store.py.",
    )
    neo4j_user: str = Field(default="neo4j")
    neo4j_password: str = Field(default="")

    # --- Secrets (Phase 6) ---
    # The bootstrap value for Key Vault resolution: a vault URL is not itself
    # a secret, so it comes from the environment like every other setting.
    # When set, `get_settings()` asks the vault for the secret fields listed
    # in `VAULT_SECRET_MAPPING` and uses any value it finds in preference to
    # the environment value; a secret the vault does not hold keeps its env
    # value. When unset, nothing changes — env only, and the Azure SDK is
    # never imported.
    azure_key_vault_url: str | None = Field(
        default=None,
        description="Azure Key Vault URL (e.g. https://auditmind-kv.vault.azure.net/). "
        "When set, secret values are read from this vault first.",
    )

    # --- Observability ---
    otel_exporter_endpoint: str = Field(
        default="localhost:4317",
        description="OTLP gRPC endpoint of the Collector every service pushes traces/metrics to "
        "— never Prometheus or a log sink directly. Unreachable in dev without docker-compose's "
        "otel-collector service running; exporters batch/retry in the background rather than "
        "failing requests when it's unreachable.",
    )

    # --- Ingestion / blob storage ---
    blob_storage_root: str = Field(
        default="./data/blobs",
        description="Local filesystem root standing in for Azure Blob Storage — see "
        "ingestion/infrastructure/local_blob_storage.py. Replaced by an Azure adapter (same "
        "BlobStorage port, new infrastructure file) when that migration happens.",
    )
    max_upload_size_bytes: int = Field(
        default=25 * 1024 * 1024,  # 25 MB
        description="Rejects an upload before it is read into memory at all if the declared "
        "Content-Length exceeds this — a resource-exhaustion guard.",
    )

    # --- Multimodal parsing (Wave 7) ---
    # Layout-aware parser backend: "local" (shipped default — native PDF
    # text + Tesseract OCR, no vendor, no key), "docling", "llamaparse",
    # "landingai", "textract", "document_ai". Vendor backends are
    # config-driven; an unconfigured vendor fails fast naming what it
    # needs (see ingestion/infrastructure/vendor_parsers.py and
    # docs/multimodal-parsing-wave7.md). No vendor key exists in this
    # environment, so the default stays "local" until a deployment sets
    # one of the keys below.
    multimodal_parser_backend: str = Field(default="local")
    # Per-page mean confidence below this routes the page to the vision
    # second reader. Default 0.80 matches the existing review threshold.
    multimodal_vision_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    # Wave 1 router alias the vision second reader asks for:
    # "audit-long-doc" (Gemini 3.1 Pro, long-doc / multimodal) by default;
    # "audit-primary" (Sonnet 5.5) is the fallback second reader.
    multimodal_vision_alias: str = Field(default="audit-long-doc")
    # The vision second reader is off by default: no API keys exist here
    # and the agent-orchestrator vision endpoint is not served yet. When
    # enabled without a gateway URL the reader reports UNAVAILABLE — it
    # never fabricates a reading.
    multimodal_vision_enabled: bool = Field(default=False)
    experimental_features_enabled: bool = Field(
        default=False,
        description=(
            "Exposes the low-value MLOps surface: experiment tracking, model-version "
            "registry endpoints, serving endpoints and the scoring playground. Off by "
            "default; the code stays, the routes answer 404."
        ),
    )
    multimodal_vision_gateway_url: str = Field(default="")

    # --- LLM verbalisation of anomaly explanations (Wave B) ---
    # The agent-orchestrator endpoint the gateway leg POSTs to
    # (``POST /v1/verbalise/anomaly-explanation``). Empty means the leg is
    # not wired: the per-engagement toggle can still be switched on, but
    # every attempt abstains as ``not_configured`` and the explanation
    # stays deterministic — the toggle alone never fabricates a
    # verbalisation. No API keys exist in this environment, so the default
    # stays empty until a deployment wires the orchestrator.
    anomaly_verbalisation_gateway_url: str = Field(default="")
    llamaparse_api_key: str = Field(default="")
    landingai_api_key: str = Field(default="")

    # --- Accounting connectors: Xero + MYOB (Phase 1, item 9) ---
    # OAuth2 client credentials for the accounting connectors. All three fields
    # must be set for a provider to count as configured; an empty default means
    # "not configured" and the connector refuses cleanly (see
    # ingestion/infrastructure/connectors/). The client secrets are secrets:
    # set them from the environment in dev, and from Azure Key Vault (see
    # VAULT_SECRET_MAPPING in shared/secrets.py) in a real deployment — never
    # commit them. No live Xero/MYOB credentials exist in this repo, and no
    # sandbox account is wired, so both connectors report "not configured"
    # until a deployment supplies them; CSV/Excel import is the working path.
    xero_client_id: str = Field(default="")
    xero_client_secret: str = Field(default="")
    xero_redirect_uri: str = Field(default="")
    # --- Xero live sync (Wave 2) ---
    # Fernet key encrypting stored Xero OAuth2 tokens at rest (see
    # xero_sync/infrastructure/token_cipher.py). No default: connecting
    # refuses until this is set, so a token is never stored in the clear.
    xero_token_encryption_key: str = Field(default="")
    # HMAC key Xero signs webhook deliveries with (``x-xero-signature``).
    # Empty means "no webhook key": webhook deliveries are rejected until
    # this is set.
    xero_webhook_key: str = Field(default="")
    myob_client_id: str = Field(default="")
    myob_client_secret: str = Field(default="")
    myob_redirect_uri: str = Field(default="")
    # --- QuickBooks + MYOB live sync (Wave C) ---
    # OAuth2 client credentials for the QuickBooks Online and MYOB live sync
    # (see accounting_sync/). All three fields must be set for a provider to
    # count as configured; an empty default means "not configured" and the
    # connector refuses cleanly. The client secrets are secrets: set them
    # from the environment in dev, and from Azure Key Vault (see
    # VAULT_SECRET_MAPPING) in a real deployment — never commit them. No live
    # QuickBooks/MYOB credentials exist in this repo, and no sandbox account
    # is wired, so both report "not configured" until a deployment supplies
    # them; CSV/Excel import is the working path.
    quickbooks_client_id: str = Field(default="")
    quickbooks_client_secret: str = Field(default="")
    quickbooks_redirect_uri: str = Field(default="")
    # QuickBooks sandbox base URL is the default: a sandbox company must
    # never be mistaken for a live one. Set false only after the production
    # app is approved in the Intuit developer portal.
    quickbooks_use_sandbox: bool = Field(default=True)
    # Fernet keys encrypting stored QuickBooks / MYOB OAuth2 tokens at rest
    # (see accounting_sync/infrastructure/token_cipher.py). No default:
    # connecting refuses until the provider's key is set, so a token is
    # never stored in the clear.
    quickbooks_token_encryption_key: str = Field(default="")
    myob_token_encryption_key: str = Field(default="")

    # --- PBC client portal (Wave 3) ---
    # Magic links live 7 days by default. The inbound-email HMAC key signs
    # deliveries to POST /v1/pbc/inbound-email (empty = hook refuses every
    # delivery); the address is the mailbox clients forward files to. The
    # agent-gateway URL wires the LLM prescreen leg (Wave 1 audit-cheap) —
    # empty means the deterministic heuristic runs and says so. Reminder
    # mail is a deployment flag: until a mail service is wired and this is
    # set, run-due lists due reminders but never marks them sent.
    pbc_magic_link_ttl_hours: int = Field(default=7 * 24, ge=1)
    pbc_inbound_email_key: str = Field(default="")
    pbc_inbound_email_address: str = Field(default="")
    pbc_prescreen_confidence_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    pbc_agent_gateway_url: str = Field(default="")
    pbc_reminder_mail_configured: bool = Field(default=False)

    # --- Rate limiting (Phase 0) ---
    # Per-minute budgets for the three buckets `shared/rate_limit.py` enforces:
    # one authenticated user, one engagement, one client IP. Defaults are
    # generous for interactive use (a human driving the UI makes tens of
    # requests a minute, not hundreds); a bulk importer that needs more raises
    # these in deployment config rather than disabling the limiter outright.
    rate_limit_per_user_per_minute: int = Field(default=300, ge=1)
    rate_limit_per_engagement_per_minute: int = Field(default=1200, ge=1)
    rate_limit_per_ip_per_minute: int = Field(default=600, ge=1)
    rate_limit_enabled: bool = Field(default=True)
    # "memory" is per process (correct for one replica); "redis" is shared by all replicas and
    # needs `redis_url` (for example redis://redis:6379/0). A Redis outage falls back to memory.
    rate_limit_backend: Literal["memory", "redis"] = Field(default="memory")
    redis_url: str = Field(default="")

    # --- Idempotency keys ---
    # `Idempotency-Key` on POST/PUT/PATCH/DELETE makes a client retry safe (see
    # `shared/idempotency.py`). "memory" is per process and only correct with one replica;
    # production runs "postgres" so every replica sees the same keys.
    # "inline" runs background work in the API process after the response (FastAPI
    # BackgroundTasks); "queue" records a durable job in platform.jobs for scripts/run_worker.py.
    job_backend: Literal["inline", "queue"] = "inline"
    # Shared cache. "redis" needs `redis_url`; a Redis outage becomes a cache miss, not an error.
    cache_backend: Literal["memory", "redis"] = "memory"
    idempotency_enabled: bool = Field(default=True)
    idempotency_backend: Literal["memory", "postgres"] = Field(default="memory")
    idempotency_ttl_seconds: int = Field(default=86_400, ge=60)

    # --- Database connection pool ---
    # Defaults equal SQLAlchemy's own (5 + 10 overflow, 30 s wait), so nothing changes until
    # deployment config sets them. `db_statement_timeout_ms=0` leaves Postgres' own default
    # (no timeout); the production standard is 30000 (docs/engineering/SYSTEM_DESIGN_STANDARDS.md).
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout_seconds: int = Field(default=30, ge=1)
    db_statement_timeout_ms: int = Field(default=0, ge=0)

    # --- Dev-only auth stand-in (Phase 0 guard) ---
    # `AUDITMIND_DEV_AUTH=1` is what switches the BFF to minting throwaway
    # RS256 tokens (`apps/web/src/server/dev-auth.ts`). It must never be on
    # outside local dev: `validate_startup_configuration` below refuses to
    # start when it is. The field defaults to False; the env var is the only
    # way to turn it on.
    dev_auth_enabled: bool = Field(default=False)

    # --- Identity / self-service signup ---
    default_engagement_id: str = Field(
        default="00000000-0000-0000-0000-0000000000e1",
        description="Engagement a self-service signup is auto-joined to (the same fixture "
        "engagement scripts/seed_dev.py seeds). Real member-invite/admin-add flows are a future "
        "addition; until then, self-service signup has exactly one engagement to join.",
    )

    self_signup_enabled: bool = Field(
        default=True,
        description="Whether POST /v1/auth/register is open. Signup joins the single shared "
        "default engagement, so a deployment that is not meant to be open to anyone who finds "
        "the URL sets AUDITMIND_SELF_SIGNUP_ENABLED=false and provisions accounts itself.",
    )

    # --- Auth wave: WebAuthn / passkeys ---
    # The relying-party id must be the registrable domain the app is served from (passkeys are
    # bound to it); ``webauthn_origin`` must be the exact origin the browser reports (scheme +
    # host + port). Defaults are the local-dev values; a deployment sets both.
    webauthn_rp_id: str = Field(default="localhost")
    webauthn_rp_name: str = Field(default="auditmind")
    webauthn_origin: str = Field(default="http://localhost:3000")

    # --- Auth wave: passkey attestation trust (Wave D) ---
    # Whether ``fmt`` ``"none"`` (no attestation statement) is accepted at registration.
    # Platform authenticators register with ``"none"`` under the default request, so this
    # defaults to True; set False to require a real attestation statement from every
    # authenticator. See identity/infrastructure/attestation_trust.py.
    webauthn_attestation_allow_none: bool = Field(default=True)
    # When True, a ``packed`` attestation carrying an ``x5c`` chain must chain to a root in
    # the trust store, and self-attestation (no ``x5c``) is rejected. When False (default),
    # the leaf certificate's own key and expiry are checked but the root is not — attestation
    # stays a liveness/integrity check, not a hardware-certification check.
    webauthn_attestation_require_trusted_root: bool = Field(default=False)
    # Path to a PEM bundle of trusted attestation root certificates (vendor roots, e.g. from
    # the FIDO Metadata Service). Empty means "no roots configured": with
    # ``require_trusted_root`` on and no roots, every ``x5c`` registration is rejected.
    # The file is validated at startup (see ``validate_startup_configuration``).
    webauthn_attestation_roots_path: str = Field(default="")

    # --- Auth wave: TOTP MFA ---
    # Fernet key encrypting TOTP secrets at rest (see identity/infrastructure/totp_cipher.py).
    # No default: enrolment refuses until this is set, so a secret is never stored in the clear.
    totp_encryption_key: str = Field(default="")
    # Versioned Fernet key ring for TOTP secrets (Wave D key rotation): comma-separated
    # ``key-id:base64-fernet-key`` entries, newest first — the first entry is the current
    # encryption key, the rest decrypt secrets encrypted under retired keys. When set, it
    # takes precedence over ``totp_encryption_key`` (which stays as the single-key fallback
    # for deployments that have not rotated yet). Generate a key id per rotation, e.g.
    # ``k202612:AAAA...``, and never reuse an id. See docs/engineering/ (Wave D doc).
    totp_encryption_keys: str = Field(default="")

    # --- Auth wave: sessions ---
    # Refresh tokens are the long-lived half of a session; access is via the short-lived bearer
    # token the BFF mints per request. Rotation happens on every refresh (see AuthWaveService).
    refresh_token_ttl_days: int = Field(default=30, ge=1, le=90)
    access_session_ttl_minutes: int = Field(default=15, ge=5, le=60)

    # --- Auth wave: Google / Microsoft OIDC SSO ---
    # Client id/secret come from the app registrations the user creates in Google Cloud Console
    # / Microsoft Entra (see docs/engineering/PHASE1_AUTH.md). Empty means "not configured":
    # the provider reports configured=false and its login button stays disabled. Redirect URIs
    # are the BFF callback URLs the registrations must list exactly.
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")
    google_redirect_uri: str = Field(default="http://localhost:3000/api/auth/sso/google/callback")
    microsoft_client_id: str = Field(default="")
    microsoft_client_secret: str = Field(default="")
    microsoft_tenant: str = Field(default="common")
    microsoft_redirect_uri: str = Field(
        default="http://localhost:3000/api/auth/sso/microsoft/callback"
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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide cached settings singleton.

    Cached because ``Settings()`` re-reads and re-validates every environment variable on
    construction — that cost should be paid once per process, not once per request. Tests that
    need different settings should construct ``Settings(...)`` directly rather than relying on
    this cache, or call ``get_settings.cache_clear()`` first.

    When ``AUDITMIND_AZURE_KEY_VAULT_URL`` is set, secret values found in the vault override
    their environment values (see ``shared/secrets.py``) — the vault is consulted once, here,
    before the frozen ``Settings`` is built, because a frozen model cannot be mutated after.
    """
    from auditmind_api.shared.secrets import resolve_secret_overrides

    overrides = resolve_secret_overrides(
        vault_url=os.environ.get("AUDITMIND_AZURE_KEY_VAULT_URL"),
        mapping=VAULT_SECRET_MAPPING,
    )
    # mypy --strict cannot check `**dict[str, str]` against the constructor
    # signature, so widen to `dict[str, Any]` — the keys are still exactly
    # the Settings field names in VAULT_SECRET_MAPPING.
    overrides_as_kwargs: dict[str, Any] = dict(overrides)
    return Settings(**overrides_as_kwargs)


#: Settings field -> Key Vault secret name. Key Vault names allow only
#: alphanumerics and dashes, so the mapping is explicit, never derived by
#: character replacement. The IaC (infra/azure/main.bicep) creates exactly
#: these secrets; a deployment that wants vault-only configuration holds all
#: of them, a deployment that wants env-only configuration holds none.
VAULT_SECRET_MAPPING: dict[str, str] = {
    "database_app_password": "database-app-password",
    "neo4j_password": "neo4j-password",
    "xero_client_secret": "xero-client-secret",
    "xero_token_encryption_key": "xero-token-encryption-key",
    "xero_webhook_key": "xero-webhook-key",
    "quickbooks_client_secret": "quickbooks-client-secret",
    "quickbooks_token_encryption_key": "quickbooks-token-encryption-key",
    "myob_token_encryption_key": "myob-token-encryption-key",
    "pbc_inbound_email_key": "pbc-inbound-email-key",
    "myob_client_secret": "myob-client-secret",
    "totp_encryption_key": "totp-encryption-key",
    "totp_encryption_keys": "totp-encryption-keys",
    "google_client_secret": "google-client-secret",
    "microsoft_client_secret": "microsoft-client-secret",
}


def validate_startup_configuration(settings: Settings) -> None:
    """Fails startup when the dev-auth stand-in is enabled outside local dev.

    Called from ``main.py``'s lifespan before anything serves traffic. Two
    independent tripwires, because either one alone would let a dev credential
    mint tokens a real deployment trusts:

    1. ``AUDITMIND_DEV_AUTH=1`` with ``environment != "dev"`` — the BFF's
       throwaway keypair must never mint in staging/prod.
    2. The Entra JWKS URI pointing at the BFF's ``/api/dev-auth/jwks.json``
       with ``environment != "dev"`` — the API side of the same stand-in,
       which would trust those mint tokens even if the BFF flag were off.

    Raises ``RuntimeError`` (not a domain error): there is no request to
    answer, and a half-started process that silently serves dev-auth traffic
    is worse than a process that refuses to start at all.
    """
    if settings.dev_auth_enabled and settings.environment != "dev":
        raise RuntimeError(
            "AUDITMIND_DEV_AUTH=1 is only allowed when AUDITMIND_ENVIRONMENT=dev; "
            f"refusing to start with environment={settings.environment!r}. In a real "
            "deployment the OIDC/Entra BFF flow replaces dev-auth entirely."
        )
    if "dev-auth" in settings.entra_jwks_uri and settings.environment != "dev":
        raise RuntimeError(
            "AUDITMIND_ENTRA_JWKS_URI points at the dev-auth JWKS stand-in "
            f"({settings.entra_jwks_uri!r}) while environment={settings.environment!r}; "
            "refusing to start. Point the JWKS URI at the real Entra tenant outside dev."
        )
    if settings.webauthn_attestation_roots_path:
        # A misconfigured trust store must fail startup, not the first passkey registration:
        # the bundle must exist and parse as at least one PEM certificate. (Checked here with
        # ``cryptography`` directly — ``shared`` cannot import the identity context that owns
        # the full loader.)
        import re as _re
        from pathlib import Path as _Path

        from cryptography.x509 import load_pem_x509_certificate as _load_pem

        path = settings.webauthn_attestation_roots_path
        try:
            pem_text = _Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(
                "AUDITMIND_WEBAUTHN_ATTESTATION_ROOTS_PATH points at a file that cannot "
                f"be read ({path!r}): {exc}."
            ) from exc
        blocks = _re.findall(
            r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
            pem_text,
            _re.DOTALL,
        )
        if not blocks:
            raise RuntimeError(
                "AUDITMIND_WEBAUTHN_ATTESTATION_ROOTS_PATH file "
                f"({path!r}) contains no PEM certificates."
            )
        for block in blocks:
            try:
                _load_pem(block.encode("utf-8"))
            except ValueError as exc:
                raise RuntimeError(
                    "AUDITMIND_WEBAUTHN_ATTESTATION_ROOTS_PATH file "
                    f"({path!r}) contains a block that is not a valid PEM certificate."
                ) from exc
    if settings.totp_encryption_keys:
        # Same rule as the attestation bundle: a bad ring fails startup, not the first TOTP
        # enrolment. Checked here with ``cryptography`` directly — ``shared`` cannot import
        # the identity context that owns the full parser.
        from cryptography.fernet import Fernet as _Fernet

        seen_ids: set[str] = set()
        for raw_entry in settings.totp_encryption_keys.split(","):
            entry = raw_entry.strip()
            if ":" not in entry:
                raise RuntimeError(
                    "AUDITMIND_TOTP_ENCRYPTION_KEYS entry "
                    f"{entry!r} is malformed — expected 'key-id:fernet-key'."
                )
            key_id, key = entry.split(":", 1)
            key_id = key_id.strip()
            if not key_id or key_id in seen_ids:
                raise RuntimeError(
                    "AUDITMIND_TOTP_ENCRYPTION_KEYS repeats or omits a key id — each "
                    "rotation needs a new, unique id."
                )
            seen_ids.add(key_id)
            try:
                _Fernet(key.strip().encode("utf-8"))
            except (ValueError, TypeError) as exc:
                raise RuntimeError(
                    "AUDITMIND_TOTP_ENCRYPTION_KEYS entry for key id "
                    f"{key_id!r} is not a valid Fernet key."
                ) from exc
