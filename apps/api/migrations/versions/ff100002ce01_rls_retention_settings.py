"""RLS for ``audit_trail.retention_settings`` (FIX 6).

``risk.rule_configs`` stays without RLS — it is a global, deployment-wide
table with no ``engagement_id`` column (see ``e1a70002ce02``'s docstring),
so no engagement-member policy can apply to it. ``retention_settings`` is
different: one row per engagement, keyed by ``engagement_id``, and it was
relying on service-layer filtering alone. This migration adds the standard
engagement-member policy, following the ``risk.verbalisation_settings``
pattern (``fb100001ce01``) exactly — same membership ``EXISTS`` check,
``ENABLE`` + ``FORCE`` row-level security, no DELETE grant change (the app
role already holds SELECT/INSERT/UPDATE only).

Safe for the retention job: ``scripts/retention_enforce.py`` connects under
the maintenance role, which the setup requires to hold ``BYPASSRLS`` (its
module docstring), so the policy does not hide rows from enforcement.

One SQL statement per ``op.execute()`` call — asyncpg refuses
multi-statement prepared calls (see d3a70008de08).

Revision ID: ff100002ce01
Revises: ff100001ce01
Create Date: 2026-12-09 19:45:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ff100002ce01"
down_revision: str | None = "ff100001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MEMBER_CHECK = """
    EXISTS (
        SELECT 1 FROM identity.engagement_members em
        WHERE em.engagement_id = audit_trail.retention_settings.engagement_id
          AND em.user_id = current_setting('app.current_user_id', true)::uuid
    )
"""


def upgrade() -> None:
    op.execute("ALTER TABLE audit_trail.retention_settings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_trail.retention_settings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY retention_settings_engagement_member_only "
        "ON audit_trail.retention_settings "
        f"USING ({_MEMBER_CHECK})"
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS retention_settings_engagement_member_only "
        "ON audit_trail.retention_settings"
    )
    # The table predates RLS: restore the pre-migration state (no RLS at
    # all), rather than leaving RLS enabled with no policy, which would
    # deny every row.
    op.execute("ALTER TABLE audit_trail.retention_settings DISABLE ROW LEVEL SECURITY")
