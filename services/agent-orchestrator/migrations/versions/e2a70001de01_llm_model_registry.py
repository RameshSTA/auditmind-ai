"""Wave 1 — LLM model registry (``agent.llm_model_versions``).

The Databricks MLflow Model Registry pattern, Postgres-sized: one row per pinned model version
(an app alias bound to one vendor model id + date), with a Champion/Challenger alias role, a
status (dev/staging/prod/archived), the prompt version it runs with, its eval scores, its
approver, when it was deployed, and its rollback target. Production callers load the *alias*,
never a version; rollback is one alias update (promote the rollback target).

* ``alias`` is the app alias (``audit-primary``, ``audit-escalation``, ...); ``vendor_model_id``
  is the pinned provider model id (``anthropic/claude-sonnet-5-5``) — the same string the
  gateway config's deployment uses, so the registry and the gateway can be compared.
* ``alias_role`` is ``champion`` (serves 100% of the alias's traffic unless a canary is set)
  or ``challenger`` (serves only its ``traffic_share`` percent, or runs in shadow at 0%).
  Exactly one production champion per alias is enforced by a partial unique index.
* ``status`` is ``dev`` | ``staging`` | ``prod`` | ``archived``; only a ``prod`` champion
  serves traffic. ``traffic_share`` is 0–100 (0 = shadow: runs in parallel, results logged,
  not shown; 5 = canary).
* ``eval_scores`` is the JSONB the promotion gate judged (citation precision/recall,
  abstention rate, cost/task, latency p50/p95) plus the ``eval_run_id`` that measured them;
  ``approver`` is the human who approved the promotion — the gate needs both the numbers
  and the human, never one alone.
* ``index_pricing`` is INDEX data (secondary aggregators, Dec 2026) with its
  ``pricing_source`` label — a budgeting estimate, never a verified vendor price.
* Global, not engagement-scoped (like ``agent.prompt_versions``): a version governs every
  engagement, and writes are role-gated in the application (Auditor/ComplianceManager).

Seeds one ``prod`` champion per Wave 1 alias from the gateway config, so the registry matches
the gateway on day one. The Bedrock ``au.`` deployment is not seeded: it is commented out in
the gateway config until its inference-profile id is confirmed.

Revision ID: e2a70001de01
Revises: d3a70007de07
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "e2a70001de01"
down_revision: str | None = "d3a70007de07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_PRICING_SOURCE = (
    "INDEX — secondary aggregators, Nov–Dec 2026. "
    "Re-check the vendor rate card before committing to a price."
)

#: (alias, vendor model id, provider, residency, index input/output price per 1M USD).
_SEED_VERSIONS: tuple[tuple[str, str, str, str, float, float], ...] = (
    ("audit-primary", "anthropic/claude-sonnet-5-5", "anthropic", "global", 2.00, 10.00),
    ("audit-escalation", "anthropic/claude-opus-5-5", "anthropic", "global", 4.00, 20.00),
    ("audit-long-doc", "gemini/gemini-3.1-pro", "gemini", "global", 2.00, 12.00),
    ("audit-cheap", "anthropic/claude-haiku-5-5", "anthropic", "global", 0.10, 0.50),
    ("audit-openai-fallback", "openai/gpt-6-sol", "openai", "global", 2.00, 10.00),
    ("audit-sovereign", "mistral/mistral-large-3", "mistral", "global", 0.50, 1.50),
    ("gpt-4o-legacy", "openai/gpt-4o", "openai", "global", 2.50, 10.00),
)


def upgrade() -> None:
    op.create_table(
        "llm_model_versions",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("alias", sa.String(64), nullable=False, index=True),
        sa.Column("vendor_model_id", sa.String(128), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="dev"),
        sa.Column("alias_role", sa.String(16), nullable=False, server_default="challenger"),
        sa.Column("traffic_share", sa.Integer, nullable=False, server_default="0"),
        sa.Column("prompt_version_id", UUID(as_uuid=True), nullable=True),
        sa.Column("eval_scores", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("eval_run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("approver", UUID(as_uuid=True), nullable=True),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rollback_target_id", UUID(as_uuid=True), nullable=True),
        sa.Column("residency", sa.String(16), nullable=False, server_default="global"),
        sa.Column("index_pricing", JSONB, nullable=True),
        sa.Column("pricing_source", sa.Text, nullable=True),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('dev', 'staging', 'prod', 'archived')",
            name="ck_llm_model_versions_status",
        ),
        sa.CheckConstraint(
            "alias_role IN ('champion', 'challenger')",
            name="ck_llm_model_versions_alias_role",
        ),
        sa.CheckConstraint(
            "traffic_share >= 0 AND traffic_share <= 100",
            name="ck_llm_model_versions_traffic_share",
        ),
        sa.CheckConstraint(
            "residency IN ('global', 'au')",
            name="ck_llm_model_versions_residency",
        ),
        schema="agent",
    )
    # One SQL statement per op.execute() call — asyncpg refuses a prepared
    # statement containing multiple commands.
    op.execute("ALTER TABLE agent.llm_model_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent.llm_model_versions FORCE ROW LEVEL SECURITY")
    # Global-by-role, same precedent as agent.prompt_versions: every
    # authenticated role may read; writes are role-gated in the service.
    op.execute(
        "CREATE POLICY llm_model_versions_global_policy "
        "ON agent.llm_model_versions USING (true)"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON agent.llm_model_versions TO {_APP_ROLE}"
    )
    # Exactly one production champion per alias, enforced by the database.
    op.execute(
        "CREATE UNIQUE INDEX uq_llm_model_versions_one_prod_champion "
        "ON agent.llm_model_versions (alias) "
        "WHERE alias_role = 'champion' AND status = 'prod'"
    )
    # One seed row per Wave 1 alias: the prod champion the gateway already routes to.
    for alias, vendor_model_id, provider, residency, price_in, price_out in _SEED_VERSIONS:
        op.execute(
            "INSERT INTO agent.llm_model_versions "
            "(alias, vendor_model_id, provider, status, alias_role, traffic_share, "
            "residency, index_pricing, pricing_source, deployed_at, notes) VALUES ("
            f"'{alias}', '{vendor_model_id}', '{provider}', 'prod', 'champion', 100, "
            f"'{residency}', "
            f"'{{\"input_per_million\": {price_in}, \"output_per_million\": {price_out}, "
            f"\"index\": true}}'::jsonb, "
            f"'{_PRICING_SOURCE}', now(), "
            "'Seeded from config/litellm.yaml (Wave 1).')"
        )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent.llm_model_versions")
