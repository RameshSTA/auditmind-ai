"""Wave 4 — Trust Pack: SOC 2 checklist, sub-processors, report requests, eval reports.

* ``trust.soc2_controls`` — the tracked SOC 2 readiness checklist, one row per
  control, mapped to a Trust Services Criteria family (CC6 / CC7 / CC8 /
  Processing Integrity / Confidentiality) with a status
  (``not_started`` / ``in_progress`` / ``implemented``) and an evidence
  reference to the repo feature that backs it. Seeded below from what the
  repo demonstrably has — nothing here claims a control the code does not
  implement, and the Type II row itself is ``not_started``: the 3–12 month
  observation window has not begun and cannot be compressed.
* ``trust.sub_processors`` — every sub-processor that receives customer data:
  the four LLM providers behind the Wave 1 registry plus Xero (accounting
  sync, Wave 2 — not an LLM). Training / retention / residency are stated
  with their basis (vendor terms as published Dec 2026); the signed DPA
  governs, and the API says so on every read.
* ``trust.report_requests`` — requests for the SOC 2 report under NDA. A
  request is only ever recorded; no report is faked — there is no report
  file to serve until a Type II observation completes.
* ``trust.eval_reports`` — published quarterly eval reports, one snapshot
  row per engagement + period, generated only from real standing eval runs
  (see the service: no measured champion-mode runs, no publication).

Global tables (controls, sub-processors) use the same global RLS policy as
``risk.model_versions`` (``USING (true)`` — the app role is the only reader
and the API authorises above it); ``eval_reports`` carries the standard
engagement-member RLS; ``report_requests`` has a member INSERT policy and
an Admin-only SELECT/UPDATE policy (an Admin is a caller holding the Admin
engagement role on any engagement). Least-privilege grants per table.

Every ``op.execute`` below is a single SQL statement.

Revision ID: f6a70001ce01
Revises: f5a70001ce01
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "f6a70001ce01"
down_revision: str | None = "f5a70001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

#: The seeded checklist. ``status`` is the honest state of the repo at Wave 4:
#: ``implemented`` only where the feature exists and is tested, ``in_progress``
#: where part of it exists, ``not_started`` where the work has not begun —
#: including the Type II observation window itself.
_CONTROLS: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    (
        "SOC2-TYPE-II",
        "CC7",
        "SOC 2 Type II observation window",
        "not_started",
        "No observation window has started. A Type II report needs 3–12 months "
        "of operating effectiveness and cannot be compressed; this pack tracks "
        "the clock, it does not claim the report.",
        "docs/trust-pack-wave4.md",
        "The Type II clock is the one control that cannot be hurried: start the "
        "window now or the report is still missing in 12 months.",
    ),
    (
        "CC6-ACCESS-KEYS",
        "CC6",
        "Passkey sign-in (WebAuthn) with TOTP multi-factor authentication",
        "implemented",
        "Passkeys are the primary sign-in; TOTP MFA and per-device sessions "
        "with rotating refresh tokens back it.",
        "apps/api/src/auditmind_api/identity/",
        "Auth wave: passkeys, TOTP enrol/confirm, session management.",
    ),
    (
        "CC6-ACCESS-SSO",
        "CC6",
        "Single sign-on via Google / Microsoft OIDC with PKCE",
        "implemented",
        "Implemented in code; the Google/Microsoft buttons stay disabled until "
        "the firm creates its own app registrations in Google Cloud and "
        "Microsoft Entra — no sign-in is faked.",
        "apps/api/src/auditmind_api/identity/infrastructure/oidc.py",
        "SSO cannot go live until the firm's own app registrations exist.",
    ),
    (
        "CC6-ACCESS-RBAC",
        "CC6",
        "Engagement role-based access (Auditor, Fraud Analyst, Compliance "
        "Manager, CAE, Admin)",
        "implemented",
        "Every route re-checks engagement membership and role against the "
        "database; roles are never trusted from the token.",
        "apps/api/src/auditmind_api/identity/interface/dependencies.py",
        "require_engagement_member on every engagement-scoped route.",
    ),
    (
        "CC6-ACCESS-RLS",
        "CC6",
        "Row-level security on every engagement table",
        "implemented",
        "Engagement-member RLS (FORCE) on every engagement-scoped table; the "
        "session binds app.current_user_id on every request.",
        "apps/api/migrations/versions/",
        "One policy family, repeated per context migration.",
    ),
    (
        "CC6-ACCESS-SESSIONS",
        "CC6",
        "Per-device sessions with rotating refresh tokens",
        "implemented",
        "Sessions are listed and revocable per device; refresh tokens rotate.",
        "apps/api/src/auditmind_api/identity/",
        "Auth wave session management.",
    ),
    (
        "CC6-ACCESS-LEAST-PRIV",
        "CC6",
        "Least-privilege database role for the application",
        "implemented",
        "The auditmind_app role holds only SELECT/INSERT/UPDATE on the tables "
        "each migration grants — never owner, never DELETE on the trail.",
        "apps/api/migrations/versions/",
        "Per-migration GRANT statements.",
    ),
    (
        "CC7-MONITOR-TRAIL",
        "CC7",
        "Hash-chained append-only audit trail",
        "implemented",
        "Every audit event is hash-chained to the previous entry in its "
        "engagement; verification reports legacy unchained rows as legacy, "
        "not as verified.",
        "apps/api/src/auditmind_api/shared/hash_chain.py",
        "Wave 3 hash chaining; verify endpoint per engagement.",
    ),
    (
        "CC7-MONITOR-OUTPUT",
        "CC7",
        "Output monitoring of model answers (citation verification, guardrails)",
        "in_progress",
        "The citation verifier re-checks every cited span and guardrails "
        "screen prompts and outputs; a continuous output-monitoring dashboard "
        "is not yet shipped.",
        "services/agent-orchestrator/src/agent_orchestrator/application/citation_verifier.py",
        "Verifier + guardrails live; monitoring dashboard still to build.",
    ),
    (
        "CC7-MONITOR-DRIFT",
        "CC7",
        "Model drift monitoring over score distributions",
        "in_progress",
        "A PSI drift metric is computed on demand between the two most recent "
        "score versions; scheduled drift alerting is not yet wired.",
        "apps/api/src/auditmind_api/risk/application/services.py",
        "RiskService.model_drift — on demand, no alerting yet.",
    ),
    (
        "CC7-EVAL-GATE",
        "CC7",
        "Evaluation re-run on every model or prompt change (standing eval)",
        "implemented",
        "The standing set (8 cases, 2 canary) re-runs on model, prompt and "
        "AI-config changes; only a champion-mode run under the current "
        "config clears the eval-pending flag.",
        "services/agent-orchestrator/src/agent_orchestrator/application/standing_eval.py",
        "Standing set v2; per-model metrics in every run aggregate.",
    ),
    (
        "CC8-CHANGE-REGISTRY",
        "CC8",
        "Model registry with promotion gate and tested rollback",
        "implemented",
        "Promotion needs measured eval scores past every threshold plus a "
        "named human approver; rollback is one alias update to the recorded "
        "previous champion.",
        "services/agent-orchestrator/src/agent_orchestrator/application/model_registry_service.py",
        "Wave 1 registry; promote/rollback routes and tests.",
    ),
    (
        "CC8-CHANGE-PROMPTS",
        "CC8",
        "Prompt versioning with rollback",
        "implemented",
        "Prompts are versioned rows with promote/rollback; production callers "
        "load the alias, never a version.",
        "services/agent-orchestrator/src/agent_orchestrator/application/prompt_service.py",
        "Prompt registry with Champion/Challenger aliases.",
    ),
    (
        "PI-GROUNDING",
        "PI",
        "Retrieval-grounded answers with per-claim citations and abstention",
        "implemented",
        "Ray answers only from the engagement's own documents, cites a span "
        "per claim, and abstains on canary questions no passage can answer.",
        "services/agent-orchestrator/src/agent_orchestrator/application/citation_verifier.py",
        "Citation accuracy is a standing-eval metric, not a slogan.",
    ),
    (
        "PI-REDACTION",
        "PI",
        "PII redaction before any language-model call",
        "implemented",
        "TFN/BSB and other personal identifiers are redacted before text "
        "leaves for a model provider; redaction is a deterministic hook, not "
        "a prompt instruction.",
        "apps/api/src/auditmind_api/",
        "Redaction is part of the guarded LLM client path.",
    ),
    (
        "C-ISOLATION",
        "C",
        "Per-tenant isolation at the database layer",
        "implemented",
        "Engagement data is isolated by RLS on every table; a caller only "
        "ever sees engagements they belong to, enforced in the database.",
        "apps/api/migrations/versions/",
        "Engagement-member RLS on every engagement-scoped table.",
    ),
    (
        "C-SUBPROCESSORS",
        "C",
        "Sub-processor list with data handling and residency statements",
        "implemented",
        "Published by this pack (Wave 4): every LLM sub-processor with "
        "training, retention and residency stated, plus the per-tenant "
        "isolation statement.",
        "apps/api/src/auditmind_api/trust/",
        "This migration seeds trust.sub_processors.",
    ),
    (
        "CC7-VENDOR-ASSESS",
        "CC7",
        "Vendor assessments for every LLM sub-processor",
        "not_started",
        "The sub-processor list is published by this pack; formal vendor "
        "assessments (questionnaire / review of each provider's reports) "
        "have not yet been completed.",
        "docs/trust-pack-wave4.md",
        "List first, assessments next — the list does not imply them.",
    ),
)

#: The seeded sub-processors. ``trains_on_customer_data`` is False where the
#: vendor's published commercial terms say customer data is not used for
#: training, None where the question does not apply (Xero is not an LLM).
#: Every row's ``notes`` states its basis: vendor terms as published Dec
#: 2026 — the signed DPA governs, and the API repeats that on every read.
_SUB_PROCESSORS: tuple[tuple[str, str, str, bool | None, str, str, str], ...] = (
    (
        "Anthropic",
        "LLM inference — Claude Sonnet 5.5 (primary), Opus 5.5 (escalation), "
        "Haiku 5.5 (classification)",
        "Engagement text with PII redacted before sending; never raw TFN/BSB",
        False,
        "Zero-data-retention by default for API data under Anthropic "
        "commercial terms; confirm in the signed DPA.",
        "Global — direct API is US/global only. Bedrock au. (Sydney + "
        "Melbourne) route exists but is unverified; enable only after "
        "confirming the inference profile in the Bedrock console.",
        "Basis: vendor terms as published Dec 2026 — confirm against the "
        "signed DPA before relying on this entry.",
    ),
    (
        "OpenAI",
        "LLM inference — GPT-6 Sol (fallback), GPT-6 Luna (cheap tier), "
        "GPT-4o (legacy alias)",
        "Engagement text with PII redacted before sending; never raw TFN/BSB",
        False,
        "API data is not retained for training under OpenAI commercial "
        "terms; retention of API inputs follows the vendor's published "
        "policy — confirm in the signed DPA.",
        "AU storage, not AU processing — data may be processed outside "
        "Australia.",
        "Basis: vendor terms as published Dec 2026 — confirm against the "
        "signed DPA before relying on this entry.",
    ),
    (
        "Google",
        "LLM inference — Gemini 3.1 Pro (long-document review, second "
        "opinion), Gemini Flash (high-volume)",
        "Engagement text with PII redacted before sending; never raw TFN/BSB",
        False,
        "API data handling follows Google Cloud terms; confirm retention and "
        "training position in the signed agreement.",
        "Global — processing region per Google Cloud terms; no Australia-only "
        "processing commitment is claimed here.",
        "Basis: vendor terms as published Dec 2026 — confirm against the "
        "signed DPA before relying on this entry.",
    ),
    (
        "Mistral AI",
        "LLM inference — Mistral Large 3 (sovereignty / self-host option)",
        "Engagement text with PII redacted before sending; never raw TFN/BSB",
        False,
        "API data handling follows Mistral terms; self-hosted deployments "
        "keep data in the firm's own region — confirm in the signed DPA.",
        "EU-resident endpoints; self-hosted in an AU region when deployed "
        "that way.",
        "Basis: vendor terms as published Dec 2026 — confirm against the "
        "signed DPA before relying on this entry.",
    ),
    (
        "Xero",
        "Accounting sync (Wave 2) — read-only ledger and journal sync; not "
        "an LLM provider",
        "Ledger accounts, journals, bank transactions and contacts for the "
        "connected organisation",
        None,
        "Data is held in the connected Xero organisation under Xero terms; "
        "AuditMind stores a synced copy per engagement.",
        "Australia (Xero AU region).",
        "Not an LLM sub-processor — included because it receives customer "
        "data. Training does not apply.",
    ),
)


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _ts(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if not nullable else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS trust")

    op.create_table(
        "soc2_controls",
        _uuid_pk(),
        sa.Column("criterion", sa.Text, nullable=False),
        sa.Column("control_code", sa.Text, nullable=False, unique=True),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("evidence", sa.Text, nullable=False),
        sa.Column("evidence_link", sa.Text, nullable=False),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        sa.Column("observation_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observation_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        schema="trust",
    )
    for row in _CONTROLS:
        op.execute(
            sa.text(
                "INSERT INTO trust.soc2_controls "
                "(criterion, control_code, title, status, description, evidence, "
                " evidence_link, notes) "
                "VALUES (:criterion, :code, :title, :status, :description, :evidence, "
                " :link, :notes)"
            ).bindparams(
                criterion=row[1],
                code=row[0],
                title=row[2],
                status=row[3],
                description=row[4],
                # The seeded evidence is the description itself — it already
                # names the repo feature backing the control.
                evidence=row[4],
                link=row[5],
                notes=row[6],
            )
        )
    op.execute("ALTER TABLE trust.soc2_controls ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trust.soc2_controls FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY soc2_controls_global_policy "
        "ON trust.soc2_controls USING (true)"
    )
    op.execute(f"GRANT SELECT, UPDATE ON trust.soc2_controls TO {_APP_ROLE}")

    op.create_table(
        "sub_processors",
        _uuid_pk(),
        sa.Column("provider", sa.Text, nullable=False),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("data_handled", sa.Text, nullable=False),
        sa.Column("trains_on_customer_data", sa.Boolean, nullable=True),
        sa.Column("retention", sa.Text, nullable=False),
        sa.Column("residency", sa.Text, nullable=False),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        _ts("created_at"),
        schema="trust",
    )
    for row in _SUB_PROCESSORS:
        op.execute(
            sa.text(
                "INSERT INTO trust.sub_processors "
                "(provider, purpose, data_handled, trains_on_customer_data, "
                " retention, residency, notes) "
                "VALUES (:provider, :purpose, :data, :trains, :retention, "
                " :residency, :notes)"
            ).bindparams(
                provider=row[0],
                purpose=row[1],
                data=row[2],
                trains=row[3],
                retention=row[4],
                residency=row[5],
                notes=row[6],
            )
        )
    op.execute("ALTER TABLE trust.sub_processors ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trust.sub_processors FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY sub_processors_global_policy "
        "ON trust.sub_processors USING (true)"
    )
    op.execute(f"GRANT SELECT ON trust.sub_processors TO {_APP_ROLE}")

    op.create_table(
        "report_requests",
        _uuid_pk(),
        sa.Column("requester_name", sa.Text, nullable=False),
        sa.Column("requester_email", sa.Text, nullable=False),
        sa.Column("organisation", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="requested"),
        sa.Column("requested_by", UUID(as_uuid=True), nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        _ts("requested_at"),
        sa.Column("fulfilled_at", sa.DateTime(timezone=True), nullable=True),
        schema="trust",
    )
    op.execute("ALTER TABLE trust.report_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trust.report_requests FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY report_requests_admin_select "
        "ON trust.report_requests FOR SELECT USING ("
        "EXISTS (SELECT 1 FROM identity.engagement_members em "
        "WHERE em.user_id = current_setting('app.current_user_id', true)::uuid "
        "AND em.role = 'Admin'))"
    )
    op.execute(
        "CREATE POLICY report_requests_member_insert "
        "ON trust.report_requests FOR INSERT WITH CHECK ("
        "EXISTS (SELECT 1 FROM identity.engagement_members em "
        "WHERE em.user_id = current_setting('app.current_user_id', true)::uuid))"
    )
    op.execute(
        "CREATE POLICY report_requests_admin_update "
        "ON trust.report_requests FOR UPDATE USING ("
        "EXISTS (SELECT 1 FROM identity.engagement_members em "
        "WHERE em.user_id = current_setting('app.current_user_id', true)::uuid "
        "AND em.role = 'Admin'))"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON trust.report_requests TO {_APP_ROLE}"
    )

    op.create_table(
        "eval_reports",
        _uuid_pk(),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column("period", sa.Text, nullable=False),
        sa.Column("method", sa.Text, nullable=False),
        sa.Column("golden_set", sa.Text, nullable=False),
        sa.Column("known_limits", sa.Text, nullable=False),
        sa.Column("per_model", JSONB, nullable=False, server_default="[]"),
        sa.Column("published_by", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text, nullable=False, server_default="published"),
        _ts("published_at"),
        schema="trust",
    )
    op.execute("ALTER TABLE trust.eval_reports ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trust.eval_reports FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY eval_reports_engagement_member_only "
        "ON trust.eval_reports USING ("
        "EXISTS (SELECT 1 FROM identity.engagement_members em "
        "WHERE em.engagement_id = trust.eval_reports.engagement_id "
        "AND em.user_id = current_setting('app.current_user_id', true)::uuid))"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON trust.eval_reports TO {_APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS eval_reports_engagement_member_only ON trust.eval_reports")
    op.drop_table("eval_reports", schema="trust")
    op.execute("DROP POLICY IF EXISTS report_requests_admin_update ON trust.report_requests")
    op.execute("DROP POLICY IF EXISTS report_requests_member_insert ON trust.report_requests")
    op.execute("DROP POLICY IF EXISTS report_requests_admin_select ON trust.report_requests")
    op.drop_table("report_requests", schema="trust")
    op.execute("DROP POLICY IF EXISTS sub_processors_global_policy ON trust.sub_processors")
    op.drop_table("sub_processors", schema="trust")
    op.execute("DROP POLICY IF EXISTS soc2_controls_global_policy ON trust.soc2_controls")
    op.drop_table("soc2_controls", schema="trust")
    op.execute("DROP SCHEMA IF EXISTS trust")
