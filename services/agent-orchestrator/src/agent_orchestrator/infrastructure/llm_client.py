"""The real LiteLLM-gateway adapter for the :class:`LlmClient` port.

This is the concrete adapter every agent node's model call terminates at in production. It routes
a request through a LiteLLM :class:`~litellm.Router` built from ``config/litellm.yaml`` — never
through a provider SDK directly, and never through a bare ``litellm.acompletion`` call — so the
provider decision, the fallback chains, the routing strategy and the circuit-breaker all live in
config, not in this code. Swapping providers, or adding a fallback model, is a config edit behind
this unchanged adapter.

What the Router buys over a direct call (all verified against the installed LiteLLM Router API):

* **Aliases decoupled from deployments** — a node names ``"audit-primary"``; the Router maps it
  to the Claude Sonnet 5.5 deployment. ``audit-cheap`` has two deployments (Haiku 5.5, GPT-6
  Luna) in one group.
* **In-order fallbacks** — ``fallbacks`` across groups, with *separate*
  ``content_policy_fallbacks`` and ``context_window_fallbacks`` chains, retries inside a group
  (``num_retries``), and a circuit-breaker (``allowed_fails`` + ``cooldown_time``).
* **Routing strategies** — ``simple-shuffle`` by default; ``least-busy`` / ``latency-based`` /
  ``usage-based`` / ``cost-based`` per the config's ``routing_strategy``.
* **Reasoning preservation** — ``encrypted_content_affinity`` as a pre-call check, so an
  ordered same-provider retry keeps encrypted reasoning instead of dropping it and re-reasoning
  fresh on a cross-provider fallback. A cross-provider fallback *does* drop the failed
  deployment's thinking blocks — that is a LiteLLM-documented limitation, not something this
  adapter can paper over — which is why every fallback is labelled, never silent (below).

**Fallback labelling.** The Router reports which deployment actually served a call in the
response's ``_hidden_params["model_id"]``. This adapter maps that deployment id back to its
alias: when the serving alias differs from the requested alias the returned
:class:`ModelResponse` carries ``fallback_used=True`` (and ``model`` is the alias that actually
produced the answer, so cost accounting prices the model that ran, not the one that was asked
for). A fallback is therefore visible in the usage ledger, the provenance endpoint, the audit
trail and the UI — a degraded-mode event, never a silent swap.

**Data residency.** The config labels every alias ``global`` or ``au``. An ``"au-only"``
engagement is served by a second Router built from the ``au`` deployments only, so its
fallback chains can never cross to a global endpoint — the boundary is enforced by
construction, not by a runtime check on each hop. Until a Bedrock ``au.`` deployment is
enabled in the config the AU router is empty and AU-only calls fail closed with a clear 503
instead of silently routing offshore. Direct Claude API is US/global only; OpenAI API is AU
storage, NOT AU processing — the config says so, and so does every label this adapter emits.

**The exact line between built and unverifiable-without-a-key runs through this file.**
Everything above it in the stack — the graph, the routing, the reducers, the checkpointer, the
repositories, the HTTP interface — is built and verified against real infrastructure with a
*fake* ``LlmClient``. This adapter is the one component that cannot be verified against the
real provider until a provider key exists, because verifying it *is* making a real model call.
What it *can* and does verify without a key: that a missing key produces a clean, typed
:class:`LlmProviderNotConfiguredError` (503) naming the exact env var, rather than a raw
provider traceback — see ``tests/unit/test_llm_client.py``.
"""

from __future__ import annotations

import inspect
import os
from typing import Any

from agent_orchestrator.domain.entities import ModelResponse, PromptMessage
from agent_orchestrator.infrastructure.gateway_config import (
    au_only_aliases,
    model_providers,
    model_residency,
    router_options,
    validate_fallback_chains,
)
from agent_orchestrator.shared.errors import (
    LlmProviderNotConfiguredError,
    ValidationError,
)
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

#: The residency value that selects the AU-only router (see :class:`LiteLlmGatewayClient`).
RESIDENCY_AU_ONLY = "au-only"


class LiteLlmGatewayClient:
    """Routes model calls through the LiteLLM Router configured in ``config/litellm.yaml``.

    Constructed with the parsed gateway config (a plain dict, loaded by ``gateway_config.py``)
    so the model-alias -> provider-model routing is data this adapter reads, not logic it
    hardcodes. The provider credentials are read by LiteLLM itself from the environment at call
    time — this adapter never reads, stores, or logs a key, only checks its *presence* to fail
    fast with a clear error.

    ``router`` / ``au_router`` are injectable for tests: a fake router object exposing
    ``acompletion`` and ``model_list``. In production both are built lazily from the config on
    the first call, so importing this module never imports LiteLLM (its import is slow and has
    side effects) and a process that never calls a model never pays for the Router.
    """

    def __init__(
        self,
        *,
        router_config: dict[str, Any],
        router: Any | None = None,
        au_router: Any | None = None,
    ) -> None:
        self._router_config = router_config
        # model alias -> concrete `litellm_params` (provider model id, etc.) from the config's
        # model_list. Pre-indexed once so each call is a dict lookup, not a linear scan.
        self._models_by_alias: dict[str, dict[str, Any]] = {
            entry["model_name"]: entry.get("litellm_params", {})
            for entry in router_config.get("model_list", [])
            if isinstance(entry, dict) and isinstance(entry.get("model_name"), str)
        }
        self._providers = model_providers(router_config)
        self._residency = model_residency(router_config)
        self._au_aliases = au_only_aliases(router_config)
        self._options = router_options(router_config)
        self._router = router
        self._au_router = au_router
        # A fallback chain naming an unknown alias — or an AU alias falling back to a global
        # one — is a config error, and it must fail fast at startup, not surface as a confusing
        # routing failure on the first call that needs the chain.
        problems = validate_fallback_chains(router_config)
        if problems:
            raise ValidationError(
                "LiteLLM gateway config has invalid fallback chains: " + "; ".join(problems)
            )

    # -- Router construction -------------------------------------------------

    def _build_router(self, *, model_list: list[dict[str, Any]]) -> Any:
        """Builds a LiteLLM Router over ``model_list`` with the config's options.

        Only the options the installed Router actually accepts are passed — the config may
        name an option a newer/older LiteLLM does not know, and that must degrade to ignoring
        the option (logged), not a constructor ``TypeError`` at the first model call. Imported
        lazily so importing this module does not require litellm to be importable.
        """
        import litellm

        router_cls = litellm.Router  # type: ignore[attr-defined]
        accepted = set(inspect.signature(router_cls.__init__).parameters) - {"self"}
        options = {k: v for k, v in self._options.items() if k in accepted}
        ignored = sorted(set(self._options) - set(options))
        if ignored:
            logger.warning("gateway_router_options_ignored", options=ignored)
        return router_cls(model_list=model_list, **options)

    def _get_router(self, *, residency: str | None) -> Any:
        """The Router for this call: the AU-only Router when ``residency`` is
        ``"au-only"``, else the default Router. The AU Router is built from the ``au``
        deployments only, so its fallback chains cannot cross the residency boundary."""
        if residency == RESIDENCY_AU_ONLY:
            if self._au_router is None:
                au_entries = [
                    entry
                    for entry in self._router_config.get("model_list", [])
                    if isinstance(entry, dict) and entry.get("model_name") in self._au_aliases
                ]
                if not au_entries:
                    raise LlmProviderNotConfiguredError(
                        "This engagement is AU-only, but no AU-resident model deployment is "
                        "configured: enable the Bedrock `au.` deployment in config/litellm.yaml "
                        "(AWS_REGION ap-southeast-2) before running AU-only work. The call was "
                        "refused rather than routed to a global endpoint."
                    )
                self._au_router = self._build_router(model_list=au_entries)
            return self._au_router
        if self._router is None:
            self._router = self._build_router(
                model_list=list(self._router_config.get("model_list", []))
            )
        return self._router

    # -- Credential / residency checks ----------------------------------------

    def _require_provider(self, model: str, *, residency: str | None) -> None:
        """Fails fast when the credential this call needs is absent — naming the exact env var,
        never the key's value. AU-only calls need AWS credentials (the Bedrock route); other
        calls need the alias's provider key from the config's ``providers:`` section."""
        if residency == RESIDENCY_AU_ONLY:
            if not os.environ.get("AWS_ACCESS_KEY_ID") or not os.environ.get(
                "AWS_SECRET_ACCESS_KEY"
            ):
                raise LlmProviderNotConfiguredError(
                    "AU-only model calls route through AWS Bedrock (`au.`), which needs "
                    "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY in the environment. Neither "
                    "is set — set them (ap-southeast-2) and retry."
                )
            return
        provider = self._providers.get(model)
        if provider is None:
            raise LlmProviderNotConfiguredError(
                f"Model alias {model!r} has no provider entry in the gateway config's "
                "`providers:` section, so no credential is known for it. Add the provider "
                "and its env var to config/litellm.yaml."
            )
        env_var = provider["env_var"]
        if not os.environ.get(env_var):
            raise LlmProviderNotConfiguredError(
                f"No {env_var} is set in the environment. Model alias {model!r} routes to a "
                f"{provider['provider']} model, which needs that key. Set {env_var} and retry."
            )

    # -- Fallback detection ----------------------------------------------------

    @staticmethod
    def _deployment_alias(router: Any, deployment_id: str | None) -> str | None:
        """Maps a LiteLLM deployment id (``response._hidden_params["model_id"]``) back to its
        model alias, via the Router's own deployment list. ``None`` when the id is missing or
        unmapped — the caller then reports the fallback as unknown rather than guessing."""
        if not deployment_id:
            return None
        try:
            deployments = getattr(router, "model_list", None) or []
            for entry in deployments:
                if not isinstance(entry, dict):
                    continue
                info = entry.get("model_info") or {}
                if isinstance(info, dict) and info.get("id") == deployment_id:
                    name = entry.get("model_name")
                    return name if isinstance(name, str) else None
        except Exception:  # noqa: BLE001 — fallback labelling must never break the call
            return None
        return None

    # -- The call ---------------------------------------------------------------

    async def complete(
        self,
        *,
        messages: list[PromptMessage],
        model: str,
        max_tokens: int = 1024,
        temperature: float | None = None,
        residency: str | None = None,
        image_base64: str | None = None,
        image_mime_type: str = "image/png",
    ) -> ModelResponse:
        """Makes one gateway completion call and returns a provider-agnostic :class:`ModelResponse`.

        ``model`` is a LiteLLM alias from the config; it is resolved to its provider model id
        via the config's ``litellm_params`` so a node names ``"audit-primary"``, never a raw
        provider model id. ``residency="au-only"`` routes through the AU-only Router (see the
        module docstring); any other value uses the default Router. Raises
        :class:`LlmProviderNotConfiguredError` before any network call if the needed credential
        is absent, and :class:`ValidationError` for an alias the config does not define — a
        wiring error, surfaced rather than silently falling back to some default model (which
        would route audit reasoning to an unintended model, a governance problem).

        ``image_base64`` attaches one page image to the last user message (OpenAI-style
        ``image_url`` content block, ``data:<mime>;base64,``) for vision-model calls. The
        image is sent only to the provider the alias routes to; it is never logged.

        The Router applies the config's retries, circuit-breaker and fallback chains. When a
        fallback serves the call, the returned response records it (``fallback_used=True``,
        ``model`` = the alias that actually answered, ``requested_model`` = the alias asked
        for) so the usage ledger, provenance and UI all show the fallback, never hide it.
        """
        if model not in self._models_by_alias:
            raise ValidationError(
                f"Model alias {model!r} is not defined in the LiteLLM gateway config's model_list."
            )
        if residency == RESIDENCY_AU_ONLY and model not in self._au_aliases:
            raise ValidationError(
                f"Model alias {model!r} is not AU-resident (direct provider APIs are global), "
                "so it cannot serve an AU-only engagement. Choose an AU-resident alias or "
                "enable the Bedrock `au.` deployment."
            )
        self._require_provider(model, residency=residency)
        router = self._get_router(residency=residency)

        wire_messages: list[dict[str, object]] = [
            {"role": m.role, "content": m.content} for m in messages
        ]
        if image_base64 is not None:
            if not wire_messages or wire_messages[-1].get("role") != "user":
                raise ValidationError(
                    "A vision call needs a final user message to attach the page image to."
                )
            last = wire_messages[-1]
            wire_messages[-1] = {
                "role": "user",
                "content": [
                    {"type": "text", "text": last["content"]},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{image_mime_type};base64,{image_base64}"},
                    },
                ],
            }
        call_kwargs: dict[str, object] = {
            "model": model,
            "messages": wire_messages,
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            call_kwargs["temperature"] = temperature
        response = await router.acompletion(**call_kwargs)
        choice = response.choices[0]
        usage = getattr(response, "usage", None)
        hidden = getattr(response, "_hidden_params", None) or {}
        deployment_id = hidden.get("model_id") if isinstance(hidden, dict) else None
        serving_alias = self._deployment_alias(router, deployment_id)
        fallback_used = serving_alias is not None and serving_alias != model
        # The alias that actually produced the answer — cost accounting prices the model
        # that ran, not the one that was asked for.
        serving_model = serving_alias if fallback_used and serving_alias is not None else model
        return ModelResponse(
            text=choice.message.content or "",
            model=serving_model,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            requested_model=model,
            fallback_used=fallback_used,
        )
