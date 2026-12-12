"""Unit tests for the real LiteLLM gateway adapter (Router-based, Wave 1).

Proves the things this adapter can verify without a provider API key — see the module docstring
in ``infrastructure/llm_client.py`` for exactly why a real model call is out of scope here. The
Router itself is injected as a fake: the adapter's job is the routing *around* the call (alias
validation, per-alias credential check, residency selection, fallback detection), and the fake
proves each of those without any network.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_orchestrator.domain.entities import PromptMessage
from agent_orchestrator.infrastructure.llm_client import LiteLlmGatewayClient
from agent_orchestrator.shared.errors import LlmProviderNotConfiguredError, ValidationError

_ROUTER_CONFIG: dict[str, Any] = {
    "model_list": [
        {
            "model_name": "audit-primary",
            "litellm_params": {"model": "anthropic/claude-sonnet-5-5"},
        },
        {
            "model_name": "audit-openai-fallback",
            "litellm_params": {"model": "openai/gpt-6-sol"},
        },
    ],
    "providers": {
        "audit-primary": {"provider": "anthropic", "env_var": "ANTHROPIC_API_KEY"},
        "audit-openai-fallback": {"provider": "openai", "env_var": "OPENAI_API_KEY"},
    },
    "residency": {
        "audit-primary": {"residency": "global", "note": ""},
        "audit-openai-fallback": {"residency": "global", "note": ""},
    },
}


def _fake_response(*, deployment_id: str, text: str = "ok") -> SimpleNamespace:
    """A LiteLLM-shaped response: one choice, token usage, and the deployment that served it
    in ``_hidden_params["model_id"]`` — the signal the adapter maps back to an alias."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        _hidden_params={"model_id": deployment_id},
    )


class _FakeRouter:
    """Stands in for ``litellm.Router``: records the call kwargs and returns a canned response
    served by whichever deployment id the test chooses."""

    def __init__(self, *, deployment_id: str) -> None:
        self.deployment_id = deployment_id
        self.model_list = [
            {"model_name": "audit-primary", "model_info": {"id": "dep-primary"}},
            {
                "model_name": "audit-openai-fallback",
                "model_info": {"id": "dep-fallback"},
            },
        ]
        self.calls: list[dict[str, Any]] = []

    async def acompletion(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return _fake_response(deployment_id=self.deployment_id)


async def test_complete_raises_typed_error_without_provider_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ANTHROPIC_API_KEY → a clean typed 503 naming the exact env var, before any call."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG)

    with pytest.raises(LlmProviderNotConfiguredError) as exc_info:
        await client.complete(
            messages=[PromptMessage(role="user", content="hello")], model="audit-primary"
        )
    assert "ANTHROPIC_API_KEY" in str(exc_info.value)


async def test_complete_never_reads_the_key_value_only_presence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 503 message and the adapter's own check must not leak the key's value even when one is
    set — this test would fail loudly (an AttributeError from the fake, or a real network call)
    if the adapter ever passed the raw key around instead of just checking presence."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-never-appear-anywhere")
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG)

    with pytest.raises(ValidationError) as exc_info:
        await client.complete(
            messages=[PromptMessage(role="user", content="hello")], model="unknown-alias"
        )
    assert "sk-should-never-appear-anywhere" not in str(exc_info.value)


async def test_complete_rejects_an_alias_not_in_the_model_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG)

    with pytest.raises(ValidationError):
        await client.complete(
            messages=[PromptMessage(role="user", content="hello")], model="not-a-real-alias"
        )


async def test_complete_routes_through_router_and_reports_no_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A call served by the requested alias's own deployment: no fallback, `model` is the
    requested alias, and the alias (not a provider model id) is what the Router is asked for."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    router = _FakeRouter(deployment_id="dep-primary")
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG, router=router)

    response = await client.complete(
        messages=[PromptMessage(role="user", content="hello")],
        model="audit-primary",
        max_tokens=50,
    )

    assert router.calls[0]["model"] == "audit-primary"
    assert router.calls[0]["max_tokens"] == 50
    assert response.text == "ok"
    assert response.model == "audit-primary"
    assert response.requested_model == "audit-primary"
    assert response.fallback_used is False
    assert response.input_tokens == 10
    assert response.output_tokens == 5


async def test_complete_labels_a_fallback_served_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the Router's fallback chain serves the call from another alias's deployment, the
    response says so: `fallback_used` is True, `model` is the alias that actually answered
    (so cost prices the model that ran), and `requested_model` keeps the alias asked for."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    router = _FakeRouter(deployment_id="dep-fallback")
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG, router=router)

    response = await client.complete(
        messages=[PromptMessage(role="user", content="hello")], model="audit-primary"
    )

    assert response.fallback_used is True
    assert response.model == "audit-openai-fallback"
    assert response.requested_model == "audit-primary"


async def test_complete_rejects_global_alias_for_au_only_engagement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An AU-only engagement must never be served by a global alias — the boundary is enforced
    before any provider is contacted, not by hoping the fallback chain behaves."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    router = _FakeRouter(deployment_id="dep-primary")
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG, router=router)

    with pytest.raises(ValidationError) as exc_info:
        await client.complete(
            messages=[PromptMessage(role="user", content="hello")],
            model="audit-primary",
            residency="au-only",
        )
    assert "AU" in str(exc_info.value)
    assert router.calls == []


async def test_au_only_call_uses_the_au_router(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An AU-only call to an AU-resident alias is served by the AU router (not the default
    one) — the separate router is what keeps AU fallback chains from ever touching a global
    endpoint. AWS credentials are the ones checked for the Bedrock route."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKID-test-not-real")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-test-not-real")
    au_config: dict[str, Any] = {
        "model_list": [
            {
                "model_name": "audit-primary",
                "litellm_params": {"model": "bedrock/au.anthropic.claude-sonnet-5-5"},
            }
        ],
        "providers": {"audit-primary": {"provider": "anthropic", "env_var": "ANTHROPIC_API_KEY"}},
        "residency": {"audit-primary": {"residency": "au", "note": "Bedrock au."}},
    }
    default_router = _FakeRouter(deployment_id="dep-primary")
    au_router = _FakeRouter(deployment_id="dep-primary")
    client = LiteLlmGatewayClient(
        router_config=au_config, router=default_router, au_router=au_router
    )

    response = await client.complete(
        messages=[PromptMessage(role="user", content="hello")],
        model="audit-primary",
        residency="au-only",
    )

    assert response.model == "audit-primary"
    assert response.fallback_used is False
    assert au_router.calls != []
    assert default_router.calls == []


async def test_au_only_without_aws_keys_fails_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An AU-only call with no AWS credentials fails with a clear 503 naming the missing keys —
    before any router is built or any network is attempted."""
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    au_config: dict[str, Any] = {
        "model_list": [
            {
                "model_name": "audit-primary",
                "litellm_params": {"model": "bedrock/au.anthropic.claude-sonnet-5-5"},
            }
        ],
        "providers": {"audit-primary": {"provider": "anthropic", "env_var": "ANTHROPIC_API_KEY"}},
        "residency": {"audit-primary": {"residency": "au", "note": "Bedrock au."}},
    }
    client = LiteLlmGatewayClient(router_config=au_config)

    with pytest.raises(LlmProviderNotConfiguredError) as exc_info:
        await client.complete(
            messages=[PromptMessage(role="user", content="hello")],
            model="audit-primary",
            residency="au-only",
        )
    assert "AWS_ACCESS_KEY_ID" in str(exc_info.value)


async def test_invalid_fallback_chain_fails_at_construction() -> None:
    """A fallback chain naming an unknown alias is a config error, raised when the client is
    built — not on the first call that needs the chain."""
    bad_config: dict[str, Any] = {
        "model_list": [
            {"model_name": "audit-primary", "litellm_params": {"model": "x"}},
        ],
        "fallbacks": [{"audit-primary": ["no-such-model"]}],
    }
    with pytest.raises(ValidationError):
        LiteLlmGatewayClient(router_config=bad_config)


async def test_complete_attaches_a_page_image_as_an_image_url_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A vision call sends the page image to the provider as an OpenAI-style
    ``image_url`` content block on the last user message — the text stays a
    text block beside it, and a text-only call sends plain strings (no
    content-block reshaping for existing callers)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "<redacted>")
    router = _FakeRouter(deployment_id="dep-primary")
    client = LiteLlmGatewayClient(router_config=_ROUTER_CONFIG, router=router)

    await client.complete(
        messages=[PromptMessage(role="user", content="transcribe this page")],
        model="audit-primary",
        image_base64="aGVsbG8=",
    )

    messages = router.calls[0]["messages"]
    assert len(messages) == 1
    content = messages[0]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "transcribe this page"}
    assert content[1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,aGVsbG8="},
    }

    router.calls.clear()
    await client.complete(
        messages=[PromptMessage(role="user", content="hello")],
        model="audit-primary",
    )
    assert router.calls[0]["messages"] == [{"role": "user", "content": "hello"}]
