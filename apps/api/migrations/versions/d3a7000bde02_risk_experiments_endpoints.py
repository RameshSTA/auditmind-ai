"""Phase 7 — ML experiments + serving endpoints (``risk`` schema).

* ``risk.experiments`` — MLflow-style runs: name, model name, optional
  registered version, params + metrics (JSONB), status
  (``running`` / ``completed`` / ``failed``).
* ``risk.model_endpoints`` — serving endpoints: unique name per engagement,
  the registered version served, status
  (``creating`` / ``active`` / ``inactive`` / ``failed``), deployment URL
  (NULL until actually deployed).

Both tables are engagement-scoped with the standard member RLS policy (the
same helper pattern ``d3a70008de08`` established).

Revision ID: d3a7000bde02
Revises: d3a7000ade01
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a7000bde02"
down_revision: str | None = "d3a7000ade01"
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
    _engagement_table(
        "experiments",
        "risk",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("model_name", sa.String(200), nullable=False),
        sa.Column("model_version_id", UUID(as_uuid=True), nullable=True),
        sa.Column("params", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("metrics", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(32), nullable=False, server_default="running"),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
    )

    _engagement_table(
        "model_endpoints",
        "risk",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("model_version_id", UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="creating"),
        sa.Column("url", sa.String(500), nullable=True),
        sa.Column("created_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.execute("GRANT DELETE ON risk.model_endpoints TO auditmind_app")
    op.create_unique_constraint(
        "uq_risk_model_endpoints_engagement_name",
        "model_endpoints",
        ["engagement_id", "name"],
        schema="risk",
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_risk_model_endpoints_engagement_name",
        "model_endpoints",
        schema="risk",
    )
    op.execute("REVOKE DELETE ON risk.model_endpoints FROM auditmind_app")
    op.drop_table("model_endpoints", schema="risk")
    op.drop_table("experiments", schema="risk")
