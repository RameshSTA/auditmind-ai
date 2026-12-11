"""Phase 3 — query + notebooks tables.

* ``query.saved_queries`` — a named, parameterised-query-template invocation a user
  saved for re-use (template key + bound params, never free-text SQL).
* ``query.query_runs`` — the audit record of every template execution: template,
  params, row count, duration, status/error, who ran it.
* ``query.notebooks`` / ``query.notebook_cells`` / ``query.cell_runs`` — notebooks
  with ordered cells (markdown / query / hybrid_search / agent / chart) and the
  persisted result of every cell run, so a notebook re-opened later shows what
  its cells actually returned, not a fresh guess.

All tables are engagement-scoped with the same subquery RLS pattern as
``cf444e7a5393``; ``notebook_cells``/``cell_runs`` reach the engagement through
their parent notebook (a join in the policy). No DELETE grant anywhere: saved
queries and notebooks are soft-deleted by the application (``deleted_at``) so
history stays auditable.

Revision ID: d3a70007de07
Revises: d3a70006de06
Create Date: 2026-12-02 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70007de07"
down_revision: str | None = "d3a70006de06"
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

_NOTEBOOK_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        JOIN query.notebooks nb ON nb.engagement_id = em.engagement_id
        WHERE nb.id = {table}.notebook_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""

_CELL_RUN_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        JOIN query.notebook_cells nc ON nc.id = cell_runs.cell_id
        JOIN query.notebooks nb ON nb.id = nc.notebook_id
        WHERE nb.engagement_id = em.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def _engagement_table(name: str, *columns: sa.Column) -> None:
    op.create_table(
        name,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        *columns,
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="query",
    )
    op.create_index(f"ix_{name}_engagement_id", name, ["engagement_id"], schema="query")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON query.{name} TO {_APP_ROLE}")
    op.execute(f"ALTER TABLE query.{name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE query.{name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY {name}_engagement_member_only ON query.{name}
        USING ({_MEMBER_CHECK.format(table=name)})
        """
    )


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS query")

    _engagement_table(
        "saved_queries",
        sa.Column("template_key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("params", JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    _engagement_table(
        "query_runs",
        sa.Column("template_key", sa.String(), nullable=False),
        sa.Column("params", JSONB, nullable=False, server_default="{}"),
        sa.Column("saved_query_id", UUID(as_uuid=True), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(), nullable=False, server_default="succeeded"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "run_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
    )
    _engagement_table(
        "notebooks",
        sa.Column("title", sa.String(), nullable=False),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )

    # Cells and cell runs reach the engagement through their notebook.
    op.create_table(
        "notebook_cells",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "notebook_id",
            UUID(as_uuid=True),
            sa.ForeignKey("query.notebooks.id"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("content", JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="query",
    )
    op.create_index(
        "ix_notebook_cells_notebook_id", "notebook_cells", ["notebook_id"], schema="query"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON query.notebook_cells TO {_APP_ROLE}")
    op.execute("ALTER TABLE query.notebook_cells ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE query.notebook_cells FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY notebook_cells_engagement_member_only ON query.notebook_cells
        USING ({_NOTEBOOK_MEMBER_CHECK.format(table="notebook_cells")})
        """
    )

    op.create_table(
        "cell_runs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "cell_id",
            UUID(as_uuid=True),
            sa.ForeignKey("query.notebook_cells.id"),
            nullable=False,
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="succeeded"),
        sa.Column("result", JSONB, nullable=False, server_default="{}"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "run_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="query",
    )
    op.create_index("ix_cell_runs_cell_id", "cell_runs", ["cell_id"], schema="query")
    op.execute(f"GRANT SELECT, INSERT ON query.cell_runs TO {_APP_ROLE}")
    op.execute("ALTER TABLE query.cell_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE query.cell_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY cell_runs_engagement_member_only ON query.cell_runs
        USING ({_CELL_RUN_MEMBER_CHECK})
        """
    )

    op.execute("GRANT USAGE ON SCHEMA query TO auditmind_app")


def downgrade() -> None:
    for table in ("saved_queries", "query_runs", "notebooks", "notebook_cells", "cell_runs"):
        op.execute(f"DROP POLICY IF EXISTS {table}_engagement_member_only ON query.{table}")
        op.drop_table(table, schema="query")
