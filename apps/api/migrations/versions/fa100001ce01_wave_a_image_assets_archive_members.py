"""Wave A — image + document ingestion: image assets and ZIP archive members.

Revision ID: fa100001ce01
Revises: f9a70001ce01
Create Date: 2026-12-03

Two tables in the existing ``ingestion`` schema:

* ``ingestion.image_assets`` — one row per image document (upserted by
  ``document_id``): pixel dimensions, image format, EXIF/metadata as JSON,
  thumbnail + preview blob URIs, whether a deskew was applied, whether the
  image is a photo of a paper document, and the OCR mean confidence. The
  original image bytes already live in blob storage behind the
  ``ingestion.documents`` row; this table is the image-specific provenance
  for that row. SELECT/INSERT/UPDATE (upsert path only), no delete.
* ``ingestion.archive_members`` — one row per member of an uploaded ZIP
  archive: the parent (archive) document, the member's filename / mime
  type / SHA-256, the child document it was ingested as (null when the
  member could not be ingested), and its status + error. Append-only
  (SELECT/INSERT grants only) — the archive's expansion is a record, never
  edited. Unsupported members are recorded here as ``failed`` with the
  reason, never silently dropped.

RLS is the standard engagement-member policy on both tables; the app role
gets the least privilege each table needs. One SQL statement per
``op.execute()`` call — asyncpg refuses multi-statement prepared calls
(see d3a70008de08).

It also adds two nullable columns to ``reporting.finding_evidence`` so
an image can be the evidence behind a finding: ``document_id`` (the
image document the cited chunk came from) and ``bbox`` (the cited span's
bounding box on its page, JSONB). Both are nullable — text evidence and
pre-Wave-A rows have neither — and the existing SELECT/INSERT grant on
that table already covers them.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "fa100001ce01"
down_revision: str | None = "f9a70001ce01"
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
    op.create_table(
        "image_assets",
        _uuid_pk(),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
            unique=True,
        ),
        _engagement_fk(),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("image_format", sa.String(16), nullable=False),
        sa.Column("exif_json", JSONB, nullable=False, server_default="{}"),
        sa.Column("thumbnail_uri", sa.String(512), nullable=True),
        sa.Column("preview_uri", sa.String(512), nullable=True),
        sa.Column("deskew_applied", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "photo_of_document", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column("ocr_mean_confidence", sa.Float(), nullable=True),
        _ts("created_at"),
        schema="ingestion",
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON ingestion.image_assets TO auditmind_app")
    op.execute("ALTER TABLE ingestion.image_assets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion.image_assets FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY image_assets_engagement_member_only ON ingestion.image_assets "
        f"USING ({_membership_check('ingestion.image_assets')})"
    )

    op.create_table(
        "archive_members",
        _uuid_pk(),
        sa.Column(
            "parent_document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=False,
            index=True,
        ),
        _engagement_fk(),
        sa.Column("member_filename", sa.String(512), nullable=False),
        sa.Column("member_mime_type", sa.String(128), nullable=False),
        sa.Column("member_sha256", sa.String(64), nullable=False),
        sa.Column(
            "child_document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=True,
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="'pending'"),
        sa.Column("error", sa.Text(), nullable=True),
        _ts("created_at"),
        schema="ingestion",
    )
    op.execute("GRANT SELECT, INSERT ON ingestion.archive_members TO auditmind_app")
    op.execute("ALTER TABLE ingestion.archive_members ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ingestion.archive_members FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY archive_members_engagement_member_only ON ingestion.archive_members "
        f"USING ({_membership_check('ingestion.archive_members')})"
    )

    # Wave A — image evidence on findings: the image document behind a
    # citation, and the cited span's bounding box on its page.
    op.add_column(
        "finding_evidence",
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ingestion.documents.id"),
            nullable=True,
        ),
        schema="reporting",
    )
    op.add_column(
        "finding_evidence",
        sa.Column("bbox", JSONB, nullable=True),
        schema="reporting",
    )


def downgrade() -> None:
    op.drop_column("finding_evidence", "bbox", schema="reporting")
    op.drop_column("finding_evidence", "document_id", schema="reporting")
    op.drop_table("archive_members", schema="ingestion")
    op.drop_table("image_assets", schema="ingestion")
