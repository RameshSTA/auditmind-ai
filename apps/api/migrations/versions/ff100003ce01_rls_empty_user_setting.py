"""Harden the RLS helpers against an unset or empty ``app.current_user_id`` (login 500).

Live incident, 9 Dec 2026, trace ``04d986b7dc2850e012dfc5c6042280b9``:
``POST /v1/auth/login`` 500'd with asyncpg ``InvalidTextRepresentationError``
"invalid input syntax for type uuid: ''" while ``_mfa_needed`` read
``identity.engagement_members``. The query parameters were valid UUIDs; the
empty string came from the RLS policy evaluation itself:
``current_setting('app.current_user_id', true)::uuid`` with no RLS context
bound yet in that request (the login route only binds the context after
``login_with_password`` returns). The primary fix is the ordering fix in
``AuthWaveService.login_with_password``, which binds the context immediately
after authentication; this migration is defence in depth so that any future
unbound read degrades to "deny" (NULL, row invisible) instead of a 500.

``NULLIF(..., '')::uuid`` turns both the unset (NULL) and empty-string
cases into NULL. Applied to:

- ``identity.current_user_engagement_ids()`` (``c8f21a3d5e9b``) — CREATE OR
  REPLACE.
- ``identity.current_user_is_engagement_admin(uuid)`` (``ff100001ce01``) —
  CREATE OR REPLACE, never DROP: the admin insert/delete policies depend
  on it.
- the ``engagement_members_self_only`` SELECT policy (``a0bf8e859800``) —
  DROP POLICY + CREATE POLICY with the NULLIF form.

Deliberately NOT rewriting the ~35 other inline-cast policies on other
tables here: authenticated routes bind the context via dependencies, so
those are not reachable unbound; that is a follow-up hardening pass, not
part of this incident fix.

One SQL statement per ``op.execute()`` call — asyncpg refuses
multi-statement prepared calls (see d3a70008de08).

Revision ID: ff100003ce01
Revises: ff100002ce01
Create Date: 2026-12-09 20:45:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ff100003ce01"
down_revision: str | None = "ff100002ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# NULLIF turns an unset (NULL) or empty-string setting into NULL, which the
# uuid cast accepts — and a NULL comparison matches no row, so an unbound
# read is denied instead of raising InvalidTextRepresentationError.
_CURRENT_USER_ID = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"

# The stored role values — ``EngagementRole.COMPLIANCE_MANAGER.value`` /
# ``EngagementRole.CAE.value`` — not the lowercase spellings d3a70009de09 used.
_ADMIN_ROLES_SQL = "('ComplianceManager', 'CAE')"


def upgrade() -> None:
    # CREATE OR REPLACE, not DROP + CREATE: the admin insert/delete policies
    # depend on current_user_is_engagement_admin, so DROP fails live
    # (DependentObjectsStillExistError, seen 9 Dec 2026). Same signatures,
    # so the replaces are total for the bodies.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION identity.current_user_engagement_ids()
        RETURNS SETOF uuid
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = identity, pg_temp
        AS $$
            SELECT engagement_id FROM identity.engagement_members
            WHERE user_id = {_CURRENT_USER_ID}
        $$
        """
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION identity.current_user_engagement_ids() "
        "TO auditmind_app"
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION identity.current_user_is_engagement_admin(p_engagement_id uuid)
        RETURNS boolean
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = identity, pg_temp
        AS $$
            SELECT EXISTS (
                SELECT 1 FROM identity.engagement_members
                WHERE engagement_id = p_engagement_id
                  AND user_id = {_CURRENT_USER_ID}
                  AND role IN {_ADMIN_ROLES_SQL}
            )
        $$
        """
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION "
        "identity.current_user_is_engagement_admin(uuid) TO auditmind_app"
    )
    op.execute(
        "DROP POLICY IF EXISTS engagement_members_self_only "
        "ON identity.engagement_members"
    )
    op.execute(
        f"""
        CREATE POLICY engagement_members_self_only ON identity.engagement_members
        FOR SELECT
        USING (user_id = {_CURRENT_USER_ID})
        """
    )


def downgrade() -> None:
    # Restores the pre-incident definitions verbatim (including the bare
    # cast that 500s on an unbound read) — a downgrade returns to the
    # previous schema, it does not fix it.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION identity.current_user_engagement_ids()
        RETURNS SETOF uuid
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = identity, pg_temp
        AS $$
            SELECT engagement_id FROM identity.engagement_members
            WHERE user_id = current_setting('app.current_user_id', true)::uuid
        $$
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION identity.current_user_is_engagement_admin(p_engagement_id uuid)
        RETURNS boolean
        LANGUAGE sql
        SECURITY DEFINER
        STABLE
        SET search_path = identity, pg_temp
        AS $$
            SELECT EXISTS (
                SELECT 1 FROM identity.engagement_members
                WHERE engagement_id = p_engagement_id
                  AND user_id = current_setting('app.current_user_id', true)::uuid
                  AND role IN ('ComplianceManager', 'CAE')
            )
        $$
        """
    )
    op.execute(
        "DROP POLICY IF EXISTS engagement_members_self_only "
        "ON identity.engagement_members"
    )
    op.execute(
        """
        CREATE POLICY engagement_members_self_only ON identity.engagement_members
        FOR SELECT
        USING (user_id = current_setting('app.current_user_id', true)::uuid)
        """
    )
