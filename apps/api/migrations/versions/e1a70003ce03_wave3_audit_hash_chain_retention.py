"""Wave 3 (Phase 1) — hash-chained audit trail + retention settings.

* ``audit_trail.events.prev_hash`` / ``entry_hash`` — SHA-256 hash chain
  (``shared/hash_chain.py``): each entry's hash covers its content plus the
  previous entry's hash, per engagement. Nullable: rows written before
  chaining existed have neither, and verification reports them as legacy
  rather than broken. No grant change — the existing table-level INSERT /
  SELECT grants already cover the new columns, and the append-only
  guarantee (no UPDATE/DELETE for the app role) is unchanged.
* ``audit_trail.retention_settings`` — one row per engagement holding its
  audit-trail retention period in years (default 7 when no row exists).
  Deliberately mutable (SELECT/INSERT/UPDATE for the app role), unlike
  ``events``: a setting that cannot change is not a setting. The setting
  records who changed it and when; no retention enforcement job exists
  yet — the table is the single source of truth a future job reads.

Revision ID: e1a70003ce03
Revises: e1a70002ce02
Create Date: 2026-12-03 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "e1a70003ce03"
down_revision: str | None = "e1a70002ce02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "auditmind_app"


def upgrade() -> None:
    op.add_column(
        "events",
        sa.Column("prev_hash", sa.String(64), nullable=True),
        schema="audit_trail",
    )
    op.add_column(
        "events",
        sa.Column("entry_hash", sa.String(64), nullable=True),
        schema="audit_trail",
    )

    op.create_table(
        "retention_settings",
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            primary_key=True,
        ),
        sa.Column("retain_years", sa.Integer(), nullable=False),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="audit_trail",
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON audit_trail.retention_settings TO {_APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON audit_trail.retention_settings FROM {_APP_ROLE}")
    op.drop_table("retention_settings", schema="audit_trail")
    op.drop_column("events", "entry_hash", schema="audit_trail")
    op.drop_column("events", "prev_hash", schema="audit_trail")
