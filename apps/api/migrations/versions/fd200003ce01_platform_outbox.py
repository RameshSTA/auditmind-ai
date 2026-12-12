"""Platform — transactional outbox.

* ``platform.outbox`` — events written in the same database transaction as the change that caused
  them, so an event exists if and only if the change committed. A relay (``shared/outbox.py``)
  later publishes unpublished rows and stamps ``published_at``.

The relay claims rows with ``FOR UPDATE SKIP LOCKED``, so several relays can run side by side.
Delivery is at least once: a subscriber must tolerate seeing the same event twice (use ``id`` to
de-duplicate). Do not put secrets in a payload.

No row-level security: outbox rows are infrastructure, written and read by the application role.

Revision ID: fd200003ce01
Revises: fd200002ce01
Create Date: 2026-12-10 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = "fd200003ce01"
down_revision: str | None = "fd200002ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS platform")
    op.execute("GRANT USAGE ON SCHEMA platform TO auditmind_app")
    op.create_table(
        "outbox",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("topic", sa.String(200), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        schema="platform",
    )
    op.create_index(
        "ix_outbox_unpublished",
        "outbox",
        ["id"],
        schema="platform",
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON platform.outbox TO auditmind_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE platform.outbox_id_seq TO auditmind_app")


def downgrade() -> None:
    op.drop_table("outbox", schema="platform")
