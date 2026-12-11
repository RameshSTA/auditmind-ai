"""Role matrices shared by every route module."""

from __future__ import annotations

# The same two roles apps/api's finding sign-off gate restricts to — starting a run is the
# authoring act, resolving a HITL interrupt is the sign-off act, and both governance acts are
# held to the identical role matrix (domain/agents.py's HitlDecision docstring).
_CAN_START_RUNS = ("Auditor", "FraudAnalyst", "ComplianceManager")
_CAN_RESOLVE_HITL = ("Auditor", "FraudAnalyst")
# The roles allowed to change an engagement's AI settings. Changing a model,
# guardrail strictness, or spend limit is a governance act (it changes what
# the AI does and what it may spend), so it is gated to Auditor /
# ComplianceManager like prompt-version writes — not to every run-starter.
_CAN_MANAGE_AI_CONFIG = ("Auditor", "ComplianceManager")
