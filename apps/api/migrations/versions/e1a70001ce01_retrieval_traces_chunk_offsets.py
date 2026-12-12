"""Wave 2, item 1 — retrieval traces + chunk audit-unit provenance.

* ``retrieval.retrieval_traces`` — one row per hybrid search: query, query type
  (``exact_number`` / ``conceptual``), filters, top-K, the raw per-leg rankings,
  the RRF fused order and the reranked order, the reranker label, and who ran
  it. Write-once (no UPDATE grant, no DELETE grant): the trace is the audit
  record a reviewer re-performs the search from. RLS reuses the subquery
  membership pattern every other ``retrieval`` table uses.
* ``ingestion.chunks`` gains five nullable columns — ``unit_type``,
  ``unit_ref``, ``page_number``, ``line_start``, ``line_end`` — the audit-unit
  provenance ``annotate_chunks`` computes at ingest time. Nullable so chunks
  created before this migration keep working with no recorded span.

Revision ID: e1a70001ce01
Revises: 7f3a1c9e2b84
Create Date: 2026-12-03 08:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "e1a70001ce01"
down_revision: str | None = "7f3a1c9e2b84"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_MEMBERSHIP_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = retrieval_traces.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def upgrade() -> None:
    op.create_table(
        "retrieval_traces",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("query_type", sa.String(), nullable=False),
        sa.Column("filters", JSONB(), nullable=False, server_default="{}"),
        sa.Column("top_k", sa.Integer(), nullable=False),
        sa.Column("keyword_leg", JSONB(), nullable=False, server_default="[]"),
        sa.Column("semantic_leg", JSONB(), nullable=False, server_default="[]"),
        sa.Column("fused", JSONB(), nullable=False, server_default="[]"),
        sa.Column("reranked", JSONB(), nullable=False, server_default="[]"),
        sa.Column("reranker", sa.String(), nullable=True),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        schema="retrieval",
    )
    op.create_index(
        "ix_retrieval_traces_engagement_id",
        "retrieval_traces",
        ["engagement_id"],
        schema="retrieval",
    )
    op.execute(f"GRANT USAGE ON SCHEMA retrieval TO {_APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON retrieval.retrieval_traces TO {_APP_ROLE}")
    op.execute("ALTER TABLE retrieval.retrieval_traces ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE retrieval.retrieval_traces FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY retrieval_traces_engagement_member_only ON retrieval.retrieval_traces
        USING ({_MEMBERSHIP_CHECK})
        """
    )

    op.add_column("chunks", sa.Column("unit_type", sa.String(), nullable=True), schema="ingestion")
    op.add_column("chunks", sa.Column("unit_ref", sa.String(), nullable=True), schema="ingestion")
    op.add_column(
        "chunks", sa.Column("page_number", sa.Integer(), nullable=True), schema="ingestion"
    )
    op.add_column(
        "chunks", sa.Column("line_start", sa.Integer(), nullable=True), schema="ingestion"
    )
    op.add_column(
        "chunks", sa.Column("line_end", sa.Integer(), nullable=True), schema="ingestion"
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS retrieval_traces_engagement_member_only "
        "ON retrieval.retrieval_traces"
    )
    op.drop_table("retrieval_traces", schema="retrieval")
    op.drop_column("chunks", "line_end", schema="ingestion")
    op.drop_column("chunks", "line_start", schema="ingestion")
    op.drop_column("chunks", "page_number", schema="ingestion")
    op.drop_column("chunks", "unit_ref", schema="ingestion")
    op.drop_column("chunks", "unit_type", schema="ingestion")
