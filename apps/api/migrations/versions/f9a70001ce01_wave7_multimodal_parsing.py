"""Wave 7 — multimodal parsing upgrade: layout parses, vision readings,
review queue, and per-field source snippets.

Revision ID: f9a70001ce01
Revises: f8a70001ce01
Create Date: 2026-12-03

Three tables in the existing ``ingestion`` schema, plus one additive
column on ``ingestion.extractions``:

* ``ingestion.layout_parses`` — one row per document (upserted by
  ``document_id``): the parser backend used, the overall confidence, the
  handwriting / chart-estimate rollups, the vision threshold in force,
  and the full parsed document as JSON (pages, blocks, tables with
  per-cell bounding boxes + confidence). SELECT/INSERT/UPDATE (upsert
  path only), no delete.
* ``ingestion.vision_readings`` — one row per vision second-reader run
  over one page: Wave 1 router alias asked for, whether a model actually
  answered (``llm_used``), both readings' text, and disagreements as JSON.
  Append-only (SELECT/INSERT grants only) — a second reading is a
  measurement, never edited.
* ``ingestion.parse_review_items`` — the human review queue: one row per
  value that may not auto-post (low confidence, handwriting, chart
  estimate, vision disagreement), with its reason, confidence, and source
  snippet as JSON. SELECT/INSERT + UPDATE (status / resolution /
  resolved_by / resolved_at) only; items are never deleted.
* ``ingestion.extractions.field_sources`` — per-field source snippet
  (page + bounding box + exact span + handwriting / chart-estimate flags
  + layout-aware routing), JSONB, default ``{}`` so pre-Wave-7 rows read
  as "no snippet recorded", never as a fabricated source.

RLS is the standard engagement-member policy on every table; the app role
gets the least privilege each table needs.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "f9a70001ce01"
down_revision: str | None = "f8a70001ce01"
branch_labels: str | None = None
depends_on: str | None = None

_APP_ROLE = "auditmind_app"


def _membership_check(table: str) -> str:
    return (
        "EXISTS (\n"
        "        SELECT 1 FROM identity.engagement_members em\n"
        f"        WHERE em.engagement_id = {table}.engagement_id\n"
        "          AND em.user_id = current_setting('app.current_user_id', true)::uuid\n"
        "    )"
    )


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _ts(name: str) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        nullable=False,
    )


def _engagement_fk() -> sa.Column:
    return sa.Column(
        "engagement_id",
        UUID(as_uuid=True),
        sa.ForeignKey("identity.engagements.id"),
        nullable=False,
        index=True,
    )


def upgrade() -> None:
    op.add_column(
        "extractions",
        sa.Column("field_sources", JSONB, nullable=False, server_default="{}"),
        schema="ingestion",
    )

    op.create_table(
        "layout_parses",
        _uuid_pk(),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
            unique=True,
        ),
        _engagement_fk(),
        sa.Column("backend", sa.Text(), nullable=False, server_default="local"),
        sa.Column("overall_confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("has_handwriting", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("chart_estimate_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("vision_threshold", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("layout_json", JSONB, nullable=False, server_default="{}"),
        sa.Column("error", sa.Text(), nullable=True),
        _ts("created_at"),
        schema="ingestion",
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON ingestion.layout_parses TO auditmind_app")
    op.execute("ALTER TABLE ingestion.layout_parses ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion.layout_parses FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY layout_parses_engagement_member_only ON ingestion.layout_parses "
        f"USING ({_membership_check('ingestion.layout_parses')})"
    )

    op.create_table(
        "vision_readings",
        _uuid_pk(),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
            index=True,
        ),
        _engagement_fk(),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("model_alias", sa.Text(), nullable=False, server_default=""),
        sa.Column("llm_used", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("first_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("second_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("disagreements", JSONB, nullable=False, server_default="[]"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        _ts("created_at"),
        schema="ingestion",
    )
    # Append-only: a second reading is a measurement, never edited.
    op.execute("GRANT SELECT, INSERT ON ingestion.vision_readings TO auditmind_app")
    op.execute("ALTER TABLE ingestion.vision_readings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion.vision_readings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY vision_readings_engagement_member_only ON ingestion.vision_readings "
        f"USING ({_membership_check('ingestion.vision_readings')})"
    )

    op.create_table(
        "parse_review_items",
        _uuid_pk(),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
            index=True,
        ),
        _engagement_fk(),
        sa.Column("item_kind", sa.Text(), nullable=False),
        sa.Column("field_name", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("snippet_json", JSONB, nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column(
            "resolved_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _ts("created_at"),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        schema="ingestion",
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON ingestion.parse_review_items TO auditmind_app"
    )
    op.execute("ALTER TABLE ingestion.parse_review_items ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion.parse_review_items FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY parse_review_items_engagement_member_only "
        "ON ingestion.parse_review_items "
        f"USING ({_membership_check('ingestion.parse_review_items')})"
    )


def downgrade() -> None:
    for table, policy in (
        ("parse_review_items", "parse_review_items_engagement_member_only"),
        ("vision_readings", "vision_readings_engagement_member_only"),
        ("layout_parses", "layout_parses_engagement_member_only"),
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON ingestion.{table}")
        op.drop_table(table, schema="ingestion")
    op.drop_column("extractions", "field_sources", schema="ingestion")
