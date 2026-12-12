"""Phase 7 — Spark SQL ETL pipelines (``etl`` schema).

* ``etl.pipeline_definitions`` — medallion pipeline definitions: key, name,
  schedule cron, stages (JSONB: name/kind/sql_key/target_table/dq_checks),
  source/target dataset keys, active flag. One key per engagement (unique
  index).
* ``etl.pipeline_runs`` — one row per execution: status, engine actually used
  (``pyspark-local`` or ``sqlite-compat``), stage results + DQ results
  (JSONB), error, trigger, timestamps.
* ``etl.lineage_edges`` — per successful stage, source -> target edges with
  the real materialised row count, so the catalog lineage graph can show
  pipeline-produced lineage.

All three tables are engagement-scoped with the standard member RLS policy
(the same helper pattern ``d3a70008de08`` established).

Revision ID: d3a7000ade01
Revises: d3a70009de09
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a7000ade01"
down_revision: str | None = "d3a70009de09"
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
    op.execute("CREATE SCHEMA IF NOT EXISTS etl")

    _engagement_table(
        "pipeline_definitions",
        "etl",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("schedule_cron", sa.String(100), nullable=True),
        sa.Column("stages", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column(
            "source_dataset_keys", JSONB, nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "target_dataset_keys", JSONB, nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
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
    op.create_unique_constraint(
        "uq_etl_pipeline_definitions_engagement_key",
        "pipeline_definitions",
        ["engagement_id", "key"],
        schema="etl",
    )

    _engagement_table(
        "pipeline_runs",
        "etl",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("pipeline_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("engine", sa.String(32), nullable=False),
        sa.Column("stage_results", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("dq_results", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("triggered_by", UUID(as_uuid=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )

    _engagement_table(
        "lineage_edges",
        "etl",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("engagement_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("pipeline_id", UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=False, index=True),
        sa.Column("source_dataset_key", sa.String(100), nullable=False),
        sa.Column("target_dataset_key", sa.String(100), nullable=False),
        sa.Column("label", sa.String(200), nullable=False),
        sa.Column("count", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    op.drop_table("lineage_edges", schema="etl")
    op.drop_table("pipeline_runs", schema="etl")
    op.drop_constraint(
        "uq_etl_pipeline_definitions_engagement_key",
        "pipeline_definitions",
        schema="etl",
    )
    op.drop_table("pipeline_definitions", schema="etl")
    op.execute("DROP SCHEMA IF EXISTS etl")
