"""Loads the LiteLLM gateway config from ``config/litellm.yaml``.

The gateway config is a YAML file, not inlined Python — a model or provider change is a config
edit, never a code change. This module is the one place that reads it, returning a plain dict
:class:`~agent_orchestrator.infrastructure.llm_client.LiteLlmGatewayClient` indexes by alias.

Parsed with the stdlib-adjacent ``yaml`` loader that already ships as a transitive dependency of
``litellm``/``langchain`` — no new top-level dependency taken on just to read one config file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_orchestrator.shared.errors import ValidationError
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def load_gateway_config(config_path: str) -> dict[str, Any]:
    """Read and parse the LiteLLM router config at ``config_path``.

    Raises :class:`ValidationError` (422) if the file is missing or does not contain a
    ``model_list`` — a misconfiguration that should fail fast and loud at startup, not surface as a
    confusing ``KeyError`` on the first model call. The presence of the file is a deployment
    concern; its *contents* being valid is this loader's job to check.
    """
    import yaml

    path = Path(config_path)
    if not path.is_file():
        raise ValidationError(
            f"LiteLLM gateway config not found at {config_path!r}. This service cannot route model "
            "calls without it. Set AGENT_LITELLM_CONFIG_PATH or place the file."
        )

    with path.open("r", encoding="utf-8") as handle:
        parsed = yaml.safe_load(handle)

    if not isinstance(parsed, dict) or "model_list" not in parsed:
        raise ValidationError(
            f"LiteLLM gateway config at {config_path!r} has no 'model_list' — nothing to route to."
        )

    return parsed


def model_aliases(router_config: dict[str, Any]) -> frozenset[str]:
    """The model aliases the gateway routes to — the names a per-engagement
    AI config may choose (``application/ai_config_service.py`` validates
    against this set, so a config can never name a model the gateway cannot
    route)."""
    aliases = {
        entry["model_name"]
        for entry in router_config.get("model_list", [])
        if isinstance(entry, dict) and isinstance(entry.get("model_name"), str)
    }
    return frozenset(aliases)


def model_deployments(router_config: dict[str, Any]) -> dict[str, list[str]]:
    """Per-alias vendor model ids from ``model_list`` — what the registry's ``gateway_match``
    compares against: a registry version matches the gateway when its pinned
    ``vendor_model_id`` is one of the alias's deployed ids."""
    deployments: dict[str, list[str]] = {}
    for entry in router_config.get("model_list", []):
        if not isinstance(entry, dict):
            continue
        alias = entry.get("model_name")
        params = entry.get("litellm_params")
        if not isinstance(alias, str) or not isinstance(params, dict):
            continue
        vendor_id = params.get("model")
        if isinstance(vendor_id, str) and vendor_id:
            deployments.setdefault(alias, []).append(vendor_id)
    return deployments


def model_prices(
    router_config: dict[str, Any],
) -> dict[str, tuple[float, float]]:
    """Per-alias (input, output) prices in USD per million tokens, from the
    optional ``pricing:`` section of the gateway config — the caller-supplied
    prices the usage service budgets against (see its docstring: prices are
    config, never hardcoded provider prices). An alias with no pricing entry
    is unpriced: its cost is unknown, so a spend limit can never block on
    it — it allows and logs (see ``application/orchestrator.py``).
    Malformed entries are skipped with a warning, never a startup failure:
    a bad price must degrade budgeting, not the whole service. Every price
    in the shipped config is labelled ``index: true`` — INDEX data from
    secondary aggregators, not a verified vendor rate card (see
    ``config/litellm.yaml``); the label travels with the figure wherever it
    is shown, so an index price is never quoted as a verified fact."""
    raw = router_config.get("pricing")
    if not isinstance(raw, dict):
        return {}
    prices: dict[str, tuple[float, float]] = {}
    for alias, entry in raw.items():
        # The human-readable source note, not a price entry.
        if alias == "pricing_source" or not isinstance(entry, dict):
            continue
        try:
            input_price = float(entry["input_per_million"])
            output_price = float(entry["output_per_million"])
        except (KeyError, TypeError, ValueError):
            logger.warning("gateway_pricing_skipped", alias=alias)
            continue
        if input_price < 0 or output_price < 0:
            logger.warning("gateway_pricing_skipped", alias=alias)
            continue
        prices[alias] = (input_price, output_price)
    return prices


#: The prompt-adapter families the gateway knows. A provider outside this
#: set is a config error, surfaced at startup, not a silent default.
_KNOWN_PROVIDERS = frozenset({"anthropic", "openai", "gemini", "mistral"})


def model_providers(router_config: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Per-alias provider metadata from the optional ``providers:`` section:
    ``{alias: {"provider": ..., "env_var": ...}}``. ``provider`` is the
    prompt-adapter family; ``env_var`` is the credential LiteLLM reads for
    the alias, so a missing key fails fast naming the exact variable. An
    alias with no entry has no known provider — the client treats that as
    unconfigured rather than guessing. Malformed entries are skipped with a
    warning, never a startup failure."""
    raw = router_config.get("providers")
    if not isinstance(raw, dict):
        return {}
    providers: dict[str, dict[str, str]] = {}
    for alias, entry in raw.items():
        if not isinstance(alias, str) or not isinstance(entry, dict):
            logger.warning("gateway_provider_skipped", alias=str(alias))
            continue
        provider = entry.get("provider")
        env_var = entry.get("env_var")
        if provider not in _KNOWN_PROVIDERS or not isinstance(env_var, str) or not env_var:
            logger.warning("gateway_provider_skipped", alias=alias)
            continue
        providers[alias] = {"provider": str(provider), "env_var": env_var}
    return providers


def model_residency(router_config: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Per-alias data-residency labels from the optional ``residency:``
    section: ``{alias: {"residency": "global" | "au", "note": ...}}``.
    ``global`` is the provider's default (direct Claude API is US/global
    only; OpenAI API is AU storage, NOT AU processing); ``au`` is
    documented Australia-resident processing (Bedrock ``au.`` or an
    operator-confirmed AU self-host). An alias with no entry is treated as
    ``global`` — residency is never assumed, only asserted in config."""
    raw = router_config.get("residency")
    if not isinstance(raw, dict):
        return {}
    residency: dict[str, dict[str, str]] = {}
    for alias, entry in raw.items():
        if not isinstance(alias, str) or not isinstance(entry, dict):
            logger.warning("gateway_residency_skipped", alias=str(alias))
            continue
        label = entry.get("residency")
        if label not in ("global", "au"):
            logger.warning("gateway_residency_skipped", alias=alias)
            continue
        note = entry.get("note")
        residency[alias] = {
            "residency": str(label),
            "note": note if isinstance(note, str) else "",
        }
    return residency


def au_only_aliases(router_config: dict[str, Any]) -> frozenset[str]:
    """The aliases the AU-only router may serve: those labelled ``au`` in
    the ``residency:`` section. Empty until a Bedrock ``au.`` (or
    operator-confirmed AU self-host) deployment is enabled — an empty set is
    the fail-closed state, not a misconfiguration to paper over."""
    return frozenset(
        alias for alias, info in model_residency(router_config).items() if info["residency"] == "au"
    )


def _fallback_chain(raw: object) -> list[dict[str, list[str]]]:
    """Normalises one fallback section (``fallbacks`` /
    ``content_policy_fallbacks`` / ``context_window_fallbacks``) into a list
    of ``{alias: [backup, ...]}`` dicts. Malformed entries are skipped with a
    warning — a bad chain degrades routing, never startup."""
    if not isinstance(raw, list):
        return []
    chains: list[dict[str, list[str]]] = []
    for entry in raw:
        if not isinstance(entry, dict) or len(entry) != 1:
            logger.warning("gateway_fallback_skipped", entry=str(entry))
            continue
        alias, backups = next(iter(entry.items()))
        if not isinstance(alias, str) or not isinstance(backups, list):
            logger.warning("gateway_fallback_skipped", entry=str(entry))
            continue
        clean = [b for b in backups if isinstance(b, str) and b]
        if not clean:
            logger.warning("gateway_fallback_skipped", entry=str(entry))
            continue
        chains.append({alias: clean})
    return chains


def router_options(router_config: dict[str, Any]) -> dict[str, Any]:
    """The LiteLLM Router constructor options, read from the config file:
    ``router_settings`` (retries, timeout, circuit-breaker, strategy,
    ``drop_params``, pre-call checks) plus the three fallback chains. Keys
    with no configured value are omitted, so the Router's own defaults
    apply — the config overrides, never re-states, LiteLLM defaults.
    Unknown keys in ``router_settings`` are ignored (a typo must not become
    a Router constructor error at startup)."""
    options: dict[str, Any] = {}
    settings = router_config.get("router_settings")
    if isinstance(settings, dict):
        for key in (
            "num_retries",
            "timeout",
            "allowed_fails",
            "cooldown_time",
            "routing_strategy",
            "drop_params",
        ):
            if key in settings:
                options[key] = settings[key]
        checks = settings.get("optional_pre_call_checks")
        if isinstance(checks, list) and checks:
            options["optional_pre_call_checks"] = [c for c in checks if isinstance(c, str)]
    for section in ("fallbacks", "content_policy_fallbacks", "context_window_fallbacks"):
        chain = _fallback_chain(router_config.get(section))
        if chain:
            options[section] = chain
    return options


def validate_fallback_chains(router_config: dict[str, Any]) -> list[str]:
    """Checks every fallback chain names only aliases the gateway defines,
    and that no chain for an AU-resident alias falls back to a global one
    (a residency boundary must never be crossed by a fallback). Returns the
    list of problems found — empty means the config is consistent. Pure
    validation, no raising: the caller decides whether a problem fails
    startup (the client does, loudly) or is logged."""
    problems: list[str] = []
    known = model_aliases(router_config)
    au = au_only_aliases(router_config)
    for section in ("fallbacks", "content_policy_fallbacks", "context_window_fallbacks"):
        for entry in _fallback_chain(router_config.get(section)):
            alias, backups = next(iter(entry.items()))
            if alias not in known:
                problems.append(f"{section}: {alias!r} is not a defined model alias.")
            for backup in backups:
                if backup not in known:
                    problems.append(
                        f"{section}: fallback {backup!r} for {alias!r} "
                        "is not a defined model alias."
                    )
                elif alias in au and backup not in au:
                    problems.append(
                        f"{section}: AU-resident alias {alias!r} falls back to "
                        f"global alias {backup!r} — a fallback must never cross "
                        "a data-residency boundary."
                    )
    return problems
