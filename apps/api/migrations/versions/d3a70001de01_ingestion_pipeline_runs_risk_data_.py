"""ingestion.pipeline_runs + risk.data_quality_reports — persisted DE audit records

Two append-mostly audit tables, one migration (single linear chain — the current head is
9f3b6a1c2d47, so this revision chains directly after it):

- ``ingestion.pipeline_runs``: one row per ``IngestionService.ingest_document`` call —
  status (pending/running/succeeded/failed), last completed stage, row/chunk counts, error,
  started/finished timestamps. ``document_id`` is nullable because the run is created
  before its document row exists.
- ``risk.data_quality_reports``: one row per transaction-import batch, valid or invalid —
  the persisted form of the pure ``check_transaction_records`` report (counts + the
  per-record issues JSONB), keyed by a per-import ``batch_id``.

Both tables reuse the subquery-based Row-Level Security pattern from cf444e7a5393 /
ea15243395ac: a user may act on a row iff they are presently a member of that row's
engagement, checked against ``identity.engagement_members`` on every query.

Least-privilege grants follow the codebase's column-scoped UPDATE convention
(ea15243395ac, d0e0b50dff42, 9910da8bbd2c): ``pipeline_runs`` gets SELECT/INSERT plus
UPDATE only on the columns the service actually mutates post-insert (status, stage,
counts, error, finished_at, document_id) — the run's identity/engagement can never be
rewritten. ``data_quality_reports`` is append-only (SELECT/INSERT only, no UPDATE or
DELETE grant at all), matching the audit-trail discipline: a failed import stays
auditable exactly as it was recorded.

Revision ID: d3a70001de01
Revises: 9f3b6a1c2d47
Create Date: 2026-11-29 09:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "d3a70001de01"
down_revision: str | None = "9f3b6a1c2d47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

# Same subquery pattern used elsewhere — a user may act on a row if and only if they are
# presently a member of that row's engagement, checked against the actual membership table.
_MEMBERSHIP_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = {table}.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""

# The only pipeline_runs columns the application mutates after insert (status transitions
# and stage/count progress); engagement_id / started_at are never rewritten.
_PIPELINE_RUN_MUTABLE_COLUMNS = (
    "document_id",
    "status",
    "stage",
    "rows_in",
    "rows_deduped",
    "chunks_created",
    "error",
    "finished_at",
)


def _uuid_pk_column() -> sa.Column:
    return sa.Column(
        "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _uuid_fk_column(name: str, *, references: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, UUID(as_uuid=True), sa.ForeignKey(references), nullable=nullable)


def _timestamp_column(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if not nullable else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "pipeline_runs",
        _uuid_pk_column(),
        _uuid_fk_column("engagement_id", references="identity.engagements.id"),
        _uuid_fk_column("document_id", references="ingestion.documents.id", nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="running"),
        sa.Column("stage", sa.String(), nullable=False, server_default="received"),
        sa.Column("rows_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_deduped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunks_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        _timestamp_column("started_at"),
        _timestamp_column("finished_at", nullable=True),
        schema="ingestion",
    )
    op.create_index(
        "ix_pipeline_runs_engagement_id", "pipeline_runs", ["engagement_id"], schema="ingestion"
    )
    op.create_index(
        "ix_pipeline_runs_document_id", "pipeline_runs", ["document_id"], schema="ingestion"
    )

    op.create_table(
        "data_quality_reports",
        _uuid_pk_column(),
        _uuid_fk_column("engagement_id", references="identity.engagements.id"),
        sa.Column("batch_id", UUID(as_uuid=True), nullable=False),
        sa.Column("total_records", sa.Integer(), nullable=False),
        sa.Column("error_count", sa.Integer(), nullable=False),
        sa.Column("warning_count", sa.Integer(), nullable=False),
        sa.Column("is_valid", sa.Boolean(), nullable=False),
        sa.Column(
            "issues", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        _uuid_fk_column("created_by", references="identity.users.id"),
        _timestamp_column("created_at"),
        schema="risk",
    )
    op.create_index(
        "ix_data_quality_reports_engagement_id",
        "data_quality_reports",
        ["engagement_id"],
        schema="risk",
    )
    op.create_index(
        "ix_data_quality_reports_batch_id", "data_quality_reports", ["batch_id"], schema="risk"
    )

    op.execute(f"GRANT USAGE ON SCHEMA ingestion TO {_APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON ingestion.pipeline_runs TO {_APP_ROLE}")
    op.execute(
        f"GRANT UPDATE ({', '.join(_PIPELINE_RUN_MUTABLE_COLUMNS)}) "
        f"ON ingestion.pipeline_runs TO {_APP_ROLE}"
    )
    op.execute(f"GRANT USAGE ON SCHEMA risk TO {_APP_ROLE}")
    # Append-only: no UPDATE or DELETE grant — a persisted report is never rewritten.
    op.execute(f"GRANT SELECT, INSERT ON risk.data_quality_reports TO {_APP_ROLE}")

    for schema, table in (
        ("ingestion", "pipeline_runs"),
        ("risk", "data_quality_reports"),
    ):
        op.execute(f"ALTER TABLE {schema}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {schema}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_engagement_member_only ON {schema}.{table}
            USING ({_MEMBERSHIP_CHECK.format(table=table)})
            """
        )


def downgrade() -> None:
    for schema, table in (
        ("risk", "data_quality_reports"),
        ("ingestion", "pipeline_runs"),
    ):
        op.execute(
            f"DROP POLICY IF EXISTS {table}_engagement_member_only ON {schema}.{table}"
        )
    op.drop_table("data_quality_reports", schema="risk")
    op.drop_table("pipeline_runs", schema="ingestion")
