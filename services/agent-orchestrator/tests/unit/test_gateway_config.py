"""Unit tests for the LiteLLM gateway config loader and router options.

The real committed config is loaded in one test — the loader and the shipped file must agree,
not just a loader tested against a synthetic fixture. The shipped file is also where the Wave 1
lineup lives (Sonnet 5.5 primary, Opus escalation, Gemini long-doc, cheap tier, OpenAI fallback,
Mistral sovereign, GPT-4o legacy-only), so this test pins the lineup's aliases, its fallback
chains, its residency labels and its INDEX pricing note.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_orchestrator.infrastructure.gateway_config import (
    au_only_aliases,
    load_gateway_config,
    model_aliases,
    model_prices,
    model_providers,
    model_residency,
    router_options,
    validate_fallback_chains,
)
from agent_orchestrator.shared.errors import ValidationError

_CONFIG_PATH = Path(__file__).parents[2] / "config" / "litellm.yaml"

#: The aliases the Wave 1 lineup must define (plus the two compatibility aliases).
_EXPECTED_ALIASES = {
    "audit-primary",
    "audit-escalation",
    "audit-long-doc",
    "audit-cheap",
    "audit-openai-fallback",
    "audit-sovereign",
    "gpt-4o-legacy",
    "primary-model",
    "fast-model",
}


def test_loads_the_real_committed_config() -> None:
    """The actual `config/litellm.yaml` this service ships — proves the loader and the shipped
    file agree, not just a loader tested against a synthetic fixture."""
    config = load_gateway_config(str(_CONFIG_PATH))
    aliases = {entry["model_name"] for entry in config["model_list"]}
    assert _EXPECTED_ALIASES <= aliases


def test_shipped_config_lineup_is_sonnet_primary_not_gpt4o() -> None:
    """Sonnet 5.5 is the primary model; GPT-4o exists only as the deprecated legacy alias and
    is never a default anywhere in the config."""
    config = load_gateway_config(str(_CONFIG_PATH))
    by_alias = {
        entry["model_name"]: entry["litellm_params"]["model"]
        for entry in config["model_list"]
        if isinstance(entry, dict)
    }
    assert by_alias["audit-primary"] == "anthropic/claude-sonnet-5-5"
    assert by_alias["audit-escalation"] == "anthropic/claude-opus-5-5"
    assert by_alias["audit-long-doc"] == "gemini/gemini-3.1-pro"
    assert by_alias["audit-openai-fallback"] == "openai/gpt-6-sol"
    assert by_alias["audit-sovereign"] == "mistral/mistral-large-3"
    assert by_alias["gpt-4o-legacy"] == "openai/gpt-4o"
    # The cheap group has two deployments (Haiku 5.5 + GPT-6 Luna) under one alias.
    cheap = [
        entry["litellm_params"]["model"]
        for entry in config["model_list"]
        if entry["model_name"] == "audit-cheap"
    ]
    assert cheap == ["anthropic/claude-haiku-5-5", "openai/gpt-6-luna"]


def test_shipped_config_fallback_chains_are_valid() -> None:
    """Every fallback chain names defined aliases only, with separate content-policy and
    context-window chains — and no chain falls back to a stronger, dearer tier."""
    config = load_gateway_config(str(_CONFIG_PATH))
    assert validate_fallback_chains(config) == []
    options = router_options(config)
    assert options["fallbacks"][0] == {
        "audit-primary": ["audit-openai-fallback", "audit-long-doc", "audit-cheap"]
    }
    assert {"audit-primary": ["audit-openai-fallback"]} in options["content_policy_fallbacks"]
    assert {"audit-primary": ["audit-long-doc", "audit-cheap"]} in options[
        "context_window_fallbacks"
    ]
    # Escalation falls DOWN to primary, never up to a dearer tier.
    assert options["fallbacks"][2] == {
        "audit-escalation": ["audit-primary", "audit-openai-fallback"]
    }
    # Retries inside a group + circuit-breaker + reasoning affinity, from the config.
    assert options["num_retries"] == 3
    assert options["allowed_fails"] == 3
    assert options["cooldown_time"] == 300
    assert options["routing_strategy"] == "simple-shuffle"
    assert options["drop_params"] is True
    assert options["optional_pre_call_checks"] == ["encrypted_content_affinity"]


def test_shipped_config_providers_and_residency() -> None:
    """Each alias names its provider and credential env var, and every alias is labelled for
    data residency. Direct Claude/OpenAI/Gemini APIs are global — no alias claims AU residency
    until a Bedrock `au.` deployment is enabled, so the AU router is empty (fail-closed)."""
    config = load_gateway_config(str(_CONFIG_PATH))
    providers = model_providers(config)
    assert providers["audit-primary"] == {
        "provider": "anthropic",
        "env_var": "ANTHROPIC_API_KEY",
    }
    assert providers["audit-long-doc"]["provider"] == "gemini"
    assert providers["audit-openai-fallback"]["env_var"] == "OPENAI_API_KEY"
    assert providers["audit-sovereign"]["provider"] == "mistral"
    residency = model_residency(config)
    assert all(info["residency"] == "global" for info in residency.values())
    assert au_only_aliases(config) == frozenset()


def test_shipped_config_prices_are_index_labelled() -> None:
    """Prices parse, and the config carries its INDEX source note — the figures are budgeting
    estimates from secondary aggregators, never verified vendor prices."""
    config = load_gateway_config(str(_CONFIG_PATH))
    prices = model_prices(config)
    assert prices["audit-primary"] == (2.00, 10.00)
    assert prices["audit-cheap"] == (0.10, 0.50)
    assert prices["gpt-4o-legacy"] == (2.50, 10.00)
    assert "pricing_source" in config["pricing"]
    assert "INDEX" in str(config["pricing"]["pricing_source"])


def test_missing_file_raises_validation_error() -> None:
    with pytest.raises(ValidationError):
        load_gateway_config("/nonexistent/path/litellm.yaml")


def test_file_without_model_list_raises_validation_error(tmp_path: Path) -> None:
    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text("router_settings:\n  timeout: 60\n")
    with pytest.raises(ValidationError):
        load_gateway_config(str(bad_config))


def test_validate_fallback_chains_rejects_unknown_alias() -> None:
    config = {
        "model_list": [{"model_name": "audit-primary", "litellm_params": {}}],
        "fallbacks": [{"audit-primary": ["no-such-model"]}],
    }
    problems = validate_fallback_chains(config)
    assert len(problems) == 1
    assert "no-such-model" in problems[0]


def test_validate_fallback_chains_rejects_cross_residency_fallback() -> None:
    """An AU-resident alias must never fall back to a global endpoint — the boundary is a
    validation failure in config, not a runtime surprise."""
    config = {
        "model_list": [
            {"model_name": "audit-primary", "litellm_params": {}},
            {"model_name": "audit-openai-fallback", "litellm_params": {}},
        ],
        "residency": {
            "audit-primary": {"residency": "au", "note": ""},
            "audit-openai-fallback": {"residency": "global", "note": ""},
        },
        "fallbacks": [{"audit-primary": ["audit-openai-fallback"]}],
    }
    problems = validate_fallback_chains(config)
    assert len(problems) == 1
    assert "residency" in problems[0]


def test_model_aliases_and_prices_skip_malformed_entries() -> None:
    """A bad price or provider entry degrades that alias, never the whole config load."""
    config = {
        "model_list": [{"model_name": "audit-primary", "litellm_params": {}}],
        "pricing": {"audit-primary": {"input_per_million": -1, "output_per_million": 1}},
        "providers": {"audit-primary": {"provider": "unknown-vendor", "env_var": "X"}},
    }
    assert model_aliases(config) == frozenset({"audit-primary"})
    assert model_prices(config) == {}
    assert model_providers(config) == {}
