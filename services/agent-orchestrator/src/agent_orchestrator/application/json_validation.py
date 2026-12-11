"""Server-side JSON validation — never trust the model's JSON (Wave 1, item 7).

Every model output that a caller treats as structured data is validated here, with the
stdlib only (no new dependency): the raw text is parsed, the JSON object is extracted
(even when the model wrapped it in prose), and the result is checked against the required
fields, their types and their ranges. A validation failure returns the errors — the caller
decides what to do (the eval judge treats it as "judge unavailable", never as a score).

``parse_judge_response`` is the judge's entry point: it prefers the strict-JSON contract
(``{"score": 0.0-1.0, "reason": "..."}``) and falls back to the legacy bare-number parse
only when the model returned no JSON object at all — so a model that ignores the contract
still yields a score, but a model that returns *malformed* JSON never does (rewarding
malformed JSON with a number would teach the next model the contract is optional).
"""

from __future__ import annotations

import json
from json import JSONDecodeError
from typing import Any

from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in ``text``, or ``None`` when there is none. Tolerates prose
    around the object (``raw_decode`` from the first ``{``); returns ``None`` — never
    raises — when the braces do not parse."""
    start = text.find("{")
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    try:
        parsed, _ = decoder.raw_decode(text[start:])
    except JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def validate_json_output(
    text: str,
    *,
    required: dict[str, type],
    optional: dict[str, type] | None = None,
    ranges: dict[str, tuple[float, float]] | None = None,
    allow_extra: bool = True,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validates ``text`` as a JSON object against the field spec.

    Returns ``(parsed, [])`` on success, ``(None, errors)`` on failure. Errors name the
    field and the problem (missing, wrong type, out of range, not an object) — a caller
    logs them, never shows the raw model text as a result. ``bool`` is not accepted where
    ``int`` is required (``isinstance(True, int)`` is a Python quirk, not a number)."""
    parsed = extract_json_object(text)
    if parsed is None:
        return None, ["no JSON object found in the model output"]
    errors: list[str] = []
    spec = {**required, **(optional or {})}
    for field in required:
        if field not in parsed:
            errors.append(f"missing required field: {field}")
    for field, value in parsed.items():
        expected: type | None = spec.get(field)
        if expected is None:
            if not allow_extra:
                errors.append(f"unexpected field: {field}")
            continue
        if expected is int and isinstance(value, bool):
            errors.append(f"field {field!r} must be an integer, got a boolean")
        elif expected is float and isinstance(value, int) and not isinstance(value, bool):
            # JSON has one number type: an integer score (1) is a valid float (1.0).
            pass
        elif not isinstance(value, expected):
            errors.append(
                f"field {field!r} must be {expected.__name__}, " f"got {type(value).__name__}"
            )
        elif ranges and field in ranges and isinstance(value, int | float):
            low, high = ranges[field]
            if not low <= value <= high:
                errors.append(f"field {field!r} must be between {low} and {high}")
    if errors:
        return None, errors
    return parsed, []


def parse_judge_response(text: str) -> tuple[float | None, list[str]]:
    """The eval judge's score from a model response.

    Strict JSON first (``{"score": 0.0-1.0, "reason": "..."}`` — validated, with the
    score clamped to the range by the validator, not by hope). When the model returned
    no JSON object at all, the legacy bare-number parse applies (``"Score: 0.85"`` still
    yields 0.85) — the old judge prompt asked for a bare number, and models running on
    it must not suddenly score 0.0. Malformed JSON is an error, not a fallback: a JSON
    object that fails validation returns ``(None, errors)``."""
    import re

    if "{" in text:
        parsed, errors = validate_json_output(
            text,
            required={"score": float, "reason": str},
            ranges={"score": (0.0, 1.0)},
        )
        if parsed is not None:
            return float(parsed["score"]), []
        # A "{" with no valid object: if the braces never parsed, treat it as no JSON
        # (the legacy path below may still find a number); if they parsed but the
        # fields failed, the contract was broken — report it, do not mine a number.
        if extract_json_object(text) is not None:
            return None, errors
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return None, ["no score found in the judge response"]
    return max(0.0, min(1.0, float(match.group(0)))), []
