"""Portable prompts — one skeleton, per-provider adapters (Wave 1, item 7).

A portable prompt is written once, in a provider-neutral skeleton, and rendered per provider
family at call time — so the same audit behaviour (role, refusal, tool guidance, output
contract, numbered rules) survives a model swap instead of being re-authored per vendor:

* Role + Scope — what the model is and what it may answer from.
* Refusal + Escalation — what it must refuse, and what it does instead (abstain, escalate).
* Tool guidance — how it uses the tools/passages it is given.
* Output contract — the strict output shape (JSON schema or citation format).
* Numbered rules — behaviour stated as numbered, checkable rules, never adjectives ("be
  thorough" is not a rule; "cite every sentence" is).

Adapters:

* ``anthropic`` — XML tags (``<role>``, ``<refusal>``, ``<tools>``, ``<output>``, ``<rules>``)
  in one top-level system message, the shape Claude's prompting guidance prefers.
* ``openai`` — flat labelled sections, with Role + Refusal split into a ``developer`` message
  (the instruction hierarchy OpenAI documents: developer outranks user input) and the rest as
  the system message.
* ``gemini`` — flat labelled sections as a ``systemInstruction``; the user turn puts the
  question last (Gemini reads the final instruction as the task — the caller's message
  construction, not the system text, enforces that).
* ``mistral`` — flat labelled sections (Mistral has no XML or developer-message convention).
* Unknown provider — the flat renderer: a prompt that works everywhere, never a guess at a
  vendor convention.

``AUDIT_TEMPERATURE`` is 0.0: audit work is deterministic. The stored role prompts
(``agent.prompt_versions``) stay as authored — migrating them to skeletons is out of scope;
this module governs the two prompts the eval path constructs in code (standing answerer,
eval judge), where a model swap must not silently change behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The sampling temperature for audit work — deterministic, always. A caller that wants
#: sampling must say so explicitly at the call site, never by inheriting a default.
AUDIT_TEMPERATURE = 0.0


@dataclass(frozen=True)
class PortablePrompt:
    """A provider-neutral prompt skeleton."""

    role_scope: str
    refusal_escalation: str
    tool_guidance: str
    output_contract: str
    rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderedPrompt:
    """A rendered prompt: ``system`` always, ``developer`` only for providers with a
    developer-message role (OpenAI). A caller sends the developer message first (it
    outranks user input), then the system message."""

    system: str
    developer: str | None = None


def _flat(prompt: PortablePrompt) -> str:
    sections = [
        ("ROLE AND SCOPE", prompt.role_scope),
        ("REFUSAL AND ESCALATION", prompt.refusal_escalation),
        ("TOOL GUIDANCE", prompt.tool_guidance),
        ("OUTPUT CONTRACT", prompt.output_contract),
    ]
    text = "\n\n".join(f"{label}:\n{body}" for label, body in sections)
    if prompt.rules:
        numbered = "\n".join(f"{i + 1}. {rule}" for i, rule in enumerate(prompt.rules))
        text += f"\n\nRULES:\n{numbered}"
    return text


def _xml(prompt: PortablePrompt) -> str:
    parts = [
        f"<role>\n{prompt.role_scope}\n</role>",
        f"<refusal>\n{prompt.refusal_escalation}\n</refusal>",
        f"<tools>\n{prompt.tool_guidance}\n</tools>",
        f"<output>\n{prompt.output_contract}\n</output>",
    ]
    if prompt.rules:
        numbered = "\n".join(f"{i + 1}. {rule}" for i, rule in enumerate(prompt.rules))
        parts.append(f"<rules>\n{numbered}\n</rules>")
    return "\n\n".join(parts)


def render_portable(prompt: PortablePrompt, provider: str | None) -> RenderedPrompt:
    """Renders a portable prompt for a provider family (``anthropic`` / ``openai`` /
    ``gemini`` / ``mistral``; ``None`` or unknown falls back to the flat renderer)."""
    family = (provider or "").strip().lower()
    if family == "anthropic":
        return RenderedPrompt(system=_xml(prompt))
    if family == "openai":
        return RenderedPrompt(
            system=_flat(prompt),
            developer=(
                f"ROLE AND SCOPE:\n{prompt.role_scope}\n\n"
                f"REFUSAL AND ESCALATION:\n{prompt.refusal_escalation}"
            ),
        )
    # gemini, mistral and unknown: flat labelled sections. For Gemini the system text is
    # sent as systemInstruction and the caller puts the question last in the user turn.
    return RenderedPrompt(system=_flat(prompt))


def provider_for_alias(alias: str, providers: dict[str, dict[str, str]]) -> str | None:
    """The prompt-adapter family for an alias, from the gateway config's ``providers:``
    section (``None`` when the alias has no entry — the caller renders flat)."""
    entry = providers.get(alias)
    if not isinstance(entry, dict):
        return None
    provider = entry.get("provider")
    return provider if isinstance(provider, str) and provider else None


#: The standing-eval answerer, as a portable skeleton (the prose answer with citations is
#: the output contract — the citation verifier, not JSON, checks it afterwards).
STANDING_ANSWER_PROMPT = PortablePrompt(
    role_scope=(
        "You are an audit assistant. Answer only from the passages supplied in the user " "message."
    ),
    refusal_escalation=(
        "If no passage supports an answer, refuse to answer: say so explicitly and do "
        "not invent one. Never answer from prior knowledge."
    ),
    tool_guidance=(
        "The passages are labelled [chunk:<id>]. Use only passages that directly support "
        "the sentence you write."
    ),
    output_contract=(
        "Answer in prose. Put a [chunk:<id>] citation after every sentence that uses a " "passage."
    ),
    rules=(
        "Cite every sentence that uses a passage.",
        "Do not state a figure that no passage contains.",
        "If the passages do not answer the question, refuse instead of guessing.",
    ),
)

#: The eval judge, as a portable skeleton — its output contract is strict JSON, validated
#: server-side by ``application/json_validation.py`` (never trust the model's JSON).
EVAL_JUDGE_PROMPT = PortablePrompt(
    role_scope=(
        "You are a strict evaluator for an internal-audit AI. Given a task and a gathered "
        "narrative, judge whether the narrative directly and specifically answers the task "
        "using only what is actually stated in it."
    ),
    refusal_escalation=(
        "Never reward speculation or generic language. If the narrative does not answer "
        "the task, score it low."
    ),
    tool_guidance=(
        "The answer and its passages are in the user message. Score only what the "
        "passages actually state."
    ),
    output_contract=(
        'Respond with ONLY a JSON object: {"score": <number from 0.0 to 1.0>, '
        '"reason": "<one sentence>"}. 1.0 means fully and specifically supported, 0.0 '
        "means unrelated, vague, or unsupported. No prose outside the JSON object."
    ),
    rules=(
        "Return only the JSON object — no surrounding prose.",
        "The score must be a number between 0.0 and 1.0.",
        "The reason must be one sentence.",
    ),
)
