"""Platform — idempotency keys.

* ``platform.idempotency_keys`` — one row per ``Idempotency-Key`` a client has sent on a mutating
  request: which caller (a hash of their credential), the key, a fingerprint of the request it
  was first used for, and, once the handler finished, the stored response to replay.

No row-level security: rows are not engagement data, they are keyed by a credential hash that the
caller must present to reach them, and they expire (``expires_at``, 24 hours by default).
``shared/idempotency.py`` purges an expired row when its key is reused and exposes
``purge_expired`` for the scheduler's retention pass.

Revision ID: fd200001ce01
Revises: ff100003ce01
Create Date: 2026-12-09 21:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "fd200001ce01"
down_revision: str | None = "ff100003ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS platform")
    op.execute("GRANT USAGE ON SCHEMA platform TO auditmind_app")

    op.create_table(
        "idempotency_keys",
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("headers", JSONB(), nullable=True),
        sa.Column("body", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("scope", "key", name="pk_idempotency_keys"),
        sa.CheckConstraint(
            "state IN ('in_progress', 'completed')", name="ck_idempotency_keys_state"
        ),
        schema="platform",
    )
    op.create_index(
        "ix_idempotency_keys_expires_at", "idempotency_keys", ["expires_at"], schema="platform"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON platform.idempotency_keys TO auditmind_app"
    )


def downgrade() -> None:
    op.drop_table("idempotency_keys", schema="platform")
    op.execute("DROP SCHEMA IF EXISTS platform")
