"""Grant the application role USAGE on the ``dashboards`` and ``trust`` schemas.

Same defect as ``fd200004ce01`` (``etl``): ``d3a70008de08`` and ``f6a70001ce01`` created these
schemas and granted privileges on their tables, but never ``USAGE`` on the schema itself, so any
query touching them failed with "permission denied for schema" (``GET /dashboards`` returned
HTTP 500). ``GRANT`` is idempotent.

Revision ID: fd200005ce01
Revises: fd200004ce01
Create Date: 2026-12-10 21:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "fd200005ce01"
down_revision: str | None = "fd200004ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SCHEMAS = ("dashboards", "trust")


def upgrade() -> None:
    for schema in _SCHEMAS:
        op.execute(f"GRANT USAGE ON SCHEMA {schema} TO auditmind_app")


def downgrade() -> None:
    for schema in _SCHEMAS:
        op.execute(f"REVOKE USAGE ON SCHEMA {schema} FROM auditmind_app")
