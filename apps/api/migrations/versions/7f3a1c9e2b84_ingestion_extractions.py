"""ingestion schema: extractions table (Phase 1, item 1)

One recorded invoice-extraction outcome per document: routing decision, verified
flag, reconciliation failures, extracted fields + confidences, line items. One row
per document (unique ``document_id``) — a re-run upserts the row, so the latest
routing decision is always the one on file. Same membership-derived RLS pattern
as ``documents``/``chunks``: a row is visible iff the caller is currently a
member of its engagement.

Revision ID: 7f3a1c9e2b84
Revises: d3a7000bde02
Create Date: 2026-12-03 07:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "7f3a1c9e2b84"
down_revision: str | None = "d3a7000bde02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"

_MEMBERSHIP_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = extractions.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def upgrade() -> None:
    op.create_table(
        "extractions",
        sa.Column(
            "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
        ),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=False,
        ),
        sa.Column("document_type", sa.String(), nullable=False, server_default="invoice"),
        sa.Column("routing", sa.String(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "reconciliation_passed", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("reconciliation_failures", JSONB, nullable=False, server_default="[]"),
        sa.Column("fields", JSONB, nullable=False, server_default="{}"),
        sa.Column("field_confidences", JSONB, nullable=False, server_default="{}"),
        sa.Column("line_items", JSONB, nullable=False, server_default="[]"),
        sa.Column("routing_reasons", JSONB, nullable=False, server_default="[]"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        schema="ingestion",
    )
    op.create_index(
        "ix_extractions_engagement_id", "extractions", ["engagement_id"], schema="ingestion"
    )

    # The app role upserts extraction rows (INSERT on first run, UPDATE on a
    # re-run), and reads them back for the extraction endpoint — no DELETE.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON ingestion.extractions TO {_APP_ROLE}")

    op.execute("ALTER TABLE ingestion.extractions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion.extractions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY extractions_engagement_member_only ON ingestion.extractions
        USING ({_MEMBERSHIP_CHECK})
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS extractions_engagement_member_only ON ingestion.extractions")
    op.drop_table("extractions", schema="ingestion")
