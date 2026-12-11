"""Wave 5 — MCP tool layer: external-server allow-list and call log.

Revision ID: f7a70001ce01
Revises: f6a70001ce01
Create Date: 2026-12-03

Two tables in a new ``mcp`` schema:

* ``mcp.external_servers`` — the allow-list of external MCP servers a
  buyer has approved (their SharePoint/Drive). A *global* table: the
  allow-list is tenant-wide configuration, not engagement data, so it
  gets the same ``USING (true)`` policy as the trust pack's global
  tables, with role gating in the application (only ComplianceManager /
  Auditor may add or disable a server). No credential is ever stored
  here — authentication is supplied per call by the caller.
* ``mcp.mcp_call_log`` — one row per MCP tool call, built-in or
  external, whether it succeeded, failed, or was refused. Append-only
  (SELECT/INSERT grants only, no UPDATE/DELETE): it is audit evidence,
  and the hash-chained audit trail carries the same events. RLS is the
  standard engagement-member policy — a caller only ever sees calls
  for engagements they belong to.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "f7a70001ce01"
down_revision: str | None = "f6a70001ce01"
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


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS mcp")
    op.execute("GRANT USAGE ON SCHEMA mcp TO auditmind_app")

    op.create_table(
        "external_servers",
        _uuid_pk(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column(
            "added_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
        _ts("added_at"),
        schema="mcp",
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mcp.external_servers TO auditmind_app")
    op.execute("ALTER TABLE mcp.external_servers ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mcp.external_servers FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY external_servers_global_policy "
        "ON mcp.external_servers USING (true)"
    )

    op.create_table(
        "mcp_call_log",
        _uuid_pk(),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("tool_name", sa.Text(), nullable=False),
        sa.Column(
            "engagement_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.engagements.id"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "caller_id",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("arguments", JSONB, nullable=False, server_default="{}"),
        sa.Column("result_summary", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        _ts("created_at"),
        schema="mcp",
    )
    op.create_index(
        "ix_mcp_call_log_engagement_id", "mcp_call_log", ["engagement_id"], schema="mcp"
    )
    # Append-only: SELECT/INSERT only — no UPDATE, no DELETE.
    op.execute("GRANT SELECT, INSERT ON mcp.mcp_call_log TO auditmind_app")
    op.execute("ALTER TABLE mcp.mcp_call_log ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mcp.mcp_call_log FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY mcp_call_log_engagement_member_only ON mcp.mcp_call_log "
        f"USING ({_membership_check('mcp_call_log')})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS mcp_call_log_engagement_member_only ON mcp.mcp_call_log")
    op.drop_table("mcp_call_log", schema="mcp")
    op.execute("DROP POLICY IF EXISTS external_servers_global_policy ON mcp.external_servers")
    op.drop_table("external_servers", schema="mcp")
    op.execute("DROP SCHEMA IF EXISTS mcp")
