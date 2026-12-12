"""Phase 4 — model registry + configurable dashboards.

* ``risk.model_versions`` — the fraud-ensemble registry. One row per ensemble
  version: a version string (``v1``, ``v2``, …), the four combiner weights, and
  whether it is the active version. Exactly one row may be active at a time
  (partial unique index), and the active row's weights + version string are
  what ``RiskService.compute_risk_scores`` writes into ``risk_scores``. The
  migration seeds ``v1`` with the weights ``combiner.py`` had hardcoded since
  the ensemble was built, so existing scores stay reproducible.
  Model versions are global, not engagement-scoped: the ensemble is one
  model for the whole deployment, the same precedent as the agent's
  ``agent.prompt_versions`` (``USING (true)``, role-gated in the application).
* ``dashboards.dashboard_configs`` — a saved, configurable risk dashboard per
  engagement: name + an ordered list of widgets (heatmap, vendor network,
  trends, top findings) + an optional share token. Engagement-scoped with the
  standard subquery RLS; soft-deleted by the application (``deleted_at``), no
  DELETE grant. A shared dashboard is read through its token only — the
  public endpoint returns aggregates, never raw rows.

Revision ID: d3a70008de08
Revises: d3a70007de07
Create Date: 2026-12-02 21:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70008de08"
down_revision: str | None = "d3a70007de07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = {table}.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def _engagement_table(name: str, schema: str, *columns: sa.Column) -> None:
    """Create an engagement-scoped table with the standard RLS + grants.

    NOTE: one SQL statement per op.execute() call. asyncpg (the async
    Postgres driver) refuses a prepared statement containing multiple
    commands ("cannot insert multiple commands into a prepared statement"),
    so the four statements must NOT be concatenated into one string.
    """
    op.create_table(name, *columns, schema=schema)
    op.execute(f"ALTER TABLE {schema}.{name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {schema}.{name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_member_policy ON {schema}.{name} "
        f"USING ({_MEMBER_CHECK.format(table=name)})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {schema}.{name} TO {_APP_ROLE}")


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS dashboards")

    # --- model registry (global, not engagement-scoped) -------------------
    op.create_table(
        "model_versions",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("version", sa.String(32), nullable=False, unique=True),
        sa.Column("weights", JSONB, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("is_archived", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text, nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        schema="risk",
    )
    # One SQL statement per op.execute() call — asyncpg refuses a prepared
    # statement containing multiple commands.
    op.execute("ALTER TABLE risk.model_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE risk.model_versions FORCE ROW LEVEL SECURITY")
    # Global-by-role, same precedent as agent.prompt_versions: every
    # authenticated role may read; writes are role-gated in the service.
    op.execute(
        "CREATE POLICY model_versions_global_policy ON risk.model_versions USING (true)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON risk.model_versions TO {_APP_ROLE}")
    # Exactly one active version at a time, enforced by the database.
    op.execute(
        "CREATE UNIQUE INDEX uq_model_versions_one_active "
        "ON risk.model_versions (is_active) WHERE is_active"
    )
    # Seed v1 with the weights combiner.py had hardcoded since the ensemble
    # was built, so scores computed before Phase 4 stay reproducible.
    op.execute(
        "INSERT INTO risk.model_versions (version, weights, is_active, notes) VALUES ("
        "'v1', "
        "'{\"rule_engine\": 0.40, \"isolation_forest\": 0.30, "
        "\"hdbscan_cohort\": 0.15, \"graph_centrality\": 0.15}'::jsonb, "
        "true, 'Seeded from combiner.py fixed weights (Phase 4).')"
    )

    # --- configurable dashboards ------------------------------------------
    _engagement_table(
        "dashboard_configs",
        "dashboards",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("widgets", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("is_shared", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("share_token", UUID(as_uuid=True), nullable=True, unique=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("dashboard_configs", schema="dashboards")
    op.drop_table("model_versions", schema="risk")
    op.execute("DROP SCHEMA IF EXISTS dashboards")
