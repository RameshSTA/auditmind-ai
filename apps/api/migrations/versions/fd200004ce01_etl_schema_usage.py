"""ETL — grant the application role USAGE on the ``etl`` schema.

``d3a7000ade01`` created ``etl.pipeline_definitions``, ``etl.pipeline_runs`` and
``etl.lineage_edges`` and granted table privileges, but never ``USAGE`` on the schema itself.
Without it every query touching ``etl`` fails with "permission denied for schema etl" (the catalog
lineage endpoint returned HTTP 500 because of this). Every other schema grants ``USAGE`` in the
migration that creates it. ``GRANT`` is idempotent, so this is safe on databases that already
have it.

Revision ID: fd200004ce01
Revises: fd200003ce01
Create Date: 2026-12-10 20:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "fd200004ce01"
down_revision: str | None = "fd200003ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("GRANT USAGE ON SCHEMA etl TO auditmind_app")


def downgrade() -> None:
    op.execute("REVOKE USAGE ON SCHEMA etl FROM auditmind_app")
