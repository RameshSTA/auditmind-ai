"""Named role groups for the RBAC permission matrix, used instead of repeating role tuples inline
at every route — makes each route's role restriction a one-line reference back to the matrix
instead of a list that could silently drift out of sync between routes meant to share the same
rule.

Lives in ``shared`` (not e.g. ``reporting``) because every one of reporting/risk/audit_trail/
retrieval/kg/investigations' routes references at least one of these groups — a single shared
home avoids six copies of the same three tuples. Importing ``EngagementRole`` from ``identity``
here is consistent with the "identity is a foundation layer" import-linter contract
(``pyproject.toml``): every other context already depends on identity for
``require_engagement_member`` itself.
"""

from __future__ import annotations

from auditmind_api.identity.domain.entities import EngagementRole

CAN_AUTHOR_FINDINGS = (
    EngagementRole.AUDITOR,
    EngagementRole.FRAUD_ANALYST,
    EngagementRole.COMPLIANCE_MANAGER,
)
CAN_READ_FINDINGS = (
    EngagementRole.AUDITOR,
    EngagementRole.FRAUD_ANALYST,
    EngagementRole.COMPLIANCE_MANAGER,
    EngagementRole.CAE,
)
CAN_DISPOSITION_FINDINGS = (EngagementRole.AUDITOR, EngagementRole.FRAUD_ANALYST)

#: Governance acts — adding/removing engagement members and approving reports.
#: Senior roles only: the Compliance Manager runs the engagement's governance
#: and the CAE (Chief Audit Executive) oversees it. An Auditor or Fraud
#: Analyst can confirm findings but cannot grant access or approve a report.
CAN_MANAGE_MEMBERSHIP = (
    EngagementRole.COMPLIANCE_MANAGER,
    EngagementRole.CAE,
)
CAN_APPROVE_REPORTS = (
    EngagementRole.COMPLIANCE_MANAGER,
    EngagementRole.CAE,
)

#: AI settings — the per-engagement LLM verbalisation toggle and other
#: model-behaviour switches. Auditors run the engagement's AI tools and the
#: Compliance Manager governs them; a Fraud Analyst can confirm findings
#: but cannot switch on model-written text.
CAN_MANAGE_AI_SETTINGS = (
    EngagementRole.AUDITOR,
    EngagementRole.COMPLIANCE_MANAGER,
)
