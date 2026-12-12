"""Unit tests for Wave 1 prompt portability and server-side JSON validation.

The skeleton is written once and rendered per provider family; the tests pin each
renderer's shape (XML tags for Claude, developer message for OpenAI, flat for Gemini and
Mistral, flat fallback for unknown). JSON validation is stdlib-only: the model's JSON is
never trusted raw — it is extracted, then checked field by field.
"""

from __future__ import annotations

from agent_orchestrator.application.json_validation import (
    extract_json_object,
    parse_judge_response,
    validate_json_output,
)
from agent_orchestrator.application.prompt_adapters import (
    AUDIT_TEMPERATURE,
    EVAL_JUDGE_PROMPT,
    STANDING_ANSWER_PROMPT,
    PortablePrompt,
    provider_for_alias,
    render_portable,
)

_PROMPT = PortablePrompt(
    role_scope="You are an audit assistant.",
    refusal_escalation="If no passage supports an answer, refuse.",
    tool_guidance="Use only the labelled passages.",
    output_contract='Return {"score": 0.5}.',
    rules=("Cite every sentence.", "Do not invent figures."),
)


def test_audit_temperature_is_zero() -> None:
    assert AUDIT_TEMPERATURE == 0.0


def test_anthropic_renderer_uses_xml_tags_in_one_system_message() -> None:
    rendered = render_portable(_PROMPT, "anthropic")
    assert rendered.developer is None
    assert "<role>\nYou are an audit assistant.\n</role>" in rendered.system
    assert "<refusal>\nIf no passage supports an answer, refuse.\n</refusal>" in rendered.system
    assert "<rules>\n1. Cite every sentence.\n2. Do not invent figures." in rendered.system


def test_openai_renderer_splits_role_and_refusal_into_developer_message() -> None:
    rendered = render_portable(_PROMPT, "openai")
    assert rendered.developer is not None
    assert "ROLE AND SCOPE:\nYou are an audit assistant." in rendered.developer
    assert "REFUSAL AND ESCALATION:" in rendered.developer
    assert "OUTPUT CONTRACT:" in rendered.system
    assert "RULES:\n1. Cite every sentence." in rendered.system


def test_gemini_and_mistral_render_flat_labelled_sections() -> None:
    for provider in ("gemini", "mistral"):
        rendered = render_portable(_PROMPT, provider)
        assert rendered.developer is None
        assert rendered.system.startswith("ROLE AND SCOPE:\nYou are an audit assistant.")
        assert "TOOL GUIDANCE:\nUse only the labelled passages." in rendered.system


def test_unknown_provider_falls_back_to_flat() -> None:
    assert render_portable(_PROMPT, None).system == render_portable(_PROMPT, "gemini").system
    assert (
        render_portable(_PROMPT, "some-new-vendor").system
        == render_portable(_PROMPT, "gemini").system
    )


def test_provider_for_alias_reads_the_gateway_providers_section() -> None:
    providers = {
        "audit-primary": {"provider": "anthropic", "env_var": "ANTHROPIC_API_KEY"},
        "audit-long-doc": {"provider": "gemini", "env_var": "GEMINI_API_KEY"},
    }
    assert provider_for_alias("audit-primary", providers) == "anthropic"
    assert provider_for_alias("audit-long-doc", providers) == "gemini"
    assert provider_for_alias("audit-cheap", providers) is None


def test_standing_and_judge_skeletons_carry_the_audit_contract() -> None:
    assert "refuse" in STANDING_ANSWER_PROMPT.refusal_escalation.lower()
    assert "[chunk:<id>]" in STANDING_ANSWER_PROMPT.output_contract
    assert '"score"' in EVAL_JUDGE_PROMPT.output_contract
    assert "JSON" in EVAL_JUDGE_PROMPT.output_contract


def test_extract_json_object_tolerates_surrounding_prose() -> None:
    assert extract_json_object('Here is the result: {"score": 0.85, "reason": "ok"}') == {
        "score": 0.85,
        "reason": "ok",
    }
    assert extract_json_object("no braces at all") is None
    assert extract_json_object('{"score": 0.5') is None  # unclosed: not trusted
    assert extract_json_object("[1, 2, 3]") is None  # an array is not an object


def test_validate_json_output_checks_fields_types_and_ranges() -> None:
    parsed, errors = validate_json_output(
        '{"score": 0.85, "reason": "supported"}',
        required={"score": float, "reason": str},
        ranges={"score": (0.0, 1.0)},
    )
    assert errors == [] and parsed is not None and parsed["score"] == 0.85

    _, errors = validate_json_output(
        '{"score": 1.5}',
        required={"score": float, "reason": str},
        ranges={"score": (0.0, 1.0)},
    )
    assert "missing required field: reason" in errors
    assert any("between 0.0 and 1.0" in e for e in errors)

    _, errors = validate_json_output(
        '{"score": "high", "reason": "x"}',
        required={"score": float, "reason": str},
    )
    assert any("must be float" in e for e in errors)

    # An integer score is a valid JSON number for a float field.
    parsed, errors = validate_json_output(
        '{"score": 1, "reason": "fully supported"}',
        required={"score": float, "reason": str},
        ranges={"score": (0.0, 1.0)},
    )
    assert errors == [] and parsed is not None and parsed["score"] == 1


def test_parse_judge_response_prefers_strict_json_then_legacy_number() -> None:
    score, errors = parse_judge_response(
        '{"score": 0.85, "reason": "The narrative cites the invoice total."}'
    )
    assert score == 0.85 and errors == []

    # Legacy prompt, bare number: still a score.
    score, errors = parse_judge_response("Score: 0.85")
    assert score == 0.85 and errors == []

    # Malformed JSON is an error, never a mined number.
    score, errors = parse_judge_response('{"score": 2.5, "reason": "x"}')
    assert score is None and errors

    # No JSON and no number: no score at all.
    score, errors = parse_judge_response("I cannot score this.")
    assert score is None and errors
