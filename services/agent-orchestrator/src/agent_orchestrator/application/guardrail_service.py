"""Guardrail test service — the ``POST /v1/guardrails/test`` logic, as a thin application
service over the deterministic scanners in ``application/nodes.py``.

Nothing here duplicates a pattern list: the injection/PII regexes live in exactly one place
(``nodes.py``) and this service only calls them. ``blocked`` is true exactly when an
injection pattern hits — the same ``violation`` severity the graph's input guardrail
hard-stops on. PII is never a block (the scan flags it ``soft``, routing to human review in
the graph); here it is reported and redacted, so a caller can see what would be stripped
before the text reaches a model.
"""

from __future__ import annotations

from dataclasses import dataclass

from agent_orchestrator.application.nodes import redact_pii, scan_for_injection, scan_for_pii


@dataclass(frozen=True)
class GuardrailTestResult:
    """The ``POST /v1/guardrails/test`` response shape."""

    blocked: bool
    redacted_text: str
    pii_hits: tuple[dict[str, str], ...]
    injection_hits: tuple[dict[str, str], ...]


class GuardrailService:
    """Stateless: scan one text for injection/PII and redact the PII out of it."""

    def test_text(self, text: str) -> GuardrailTestResult:
        injection_hits = tuple(scan_for_injection(text))
        pii_hits = tuple(scan_for_pii(text))
        return GuardrailTestResult(
            blocked=bool(injection_hits),
            redacted_text=redact_pii(text),
            pii_hits=pii_hits,
            injection_hits=injection_hits,
        )
