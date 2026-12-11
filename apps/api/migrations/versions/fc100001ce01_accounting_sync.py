"""Wave C — QuickBooks + MYOB live sync (read-first) + continuous monitoring.

* ``accounting_sync.oauth_states`` — pending OAuth2 authorisations (PKCE
  verifier, 10-minute expiry, single-use), provider-scoped.
* ``accounting_sync.connections`` — one provider organisation per engagement
  (``provider`` is ``quickbooks`` or ``myob``): tenant (realm id / company
  file GUID), scopes, token health (expiry times only — never token
  material), sandbox flag, call counters, per-resource watermarks.
* ``accounting_sync.tokens`` — one Fernet-ciphertext token pair per
  connection (rotation replaces the row; disconnect deletes it).
* ``accounting_sync.sync_runs`` — one row per sync, with per-resource
  results and the reconciliation proof (counts + trial-balance check) as JSONB.
* ``accounting_sync.synced_records`` — verbatim provider snapshots, upserted
  by (connection, resource, provider_id).
* ``accounting_sync.monitoring_runs`` — rule-engine re-runs on newly synced
  data, with newly raised anomaly ids and their ACFE cost-of-waiting figures.
* ``accounting_sync.monitoring_digests`` — weekly digests (capped, overflow counted).
* ``accounting_sync.sync_jobs`` — the scheduled-job queue (sync / monitoring /
  digest) with retry_count / next_attempt_at backoff; the DB is the queue,
  not a new scheduler service. Default jobs are sync every 24h and digest
  every 168h, created by the service on connect.

Every table carries engagement-member RLS (``FORCE``), the same subquery
pattern as the earlier contexts. The ``tokens`` policy joins through its
connection row, since the token row itself carries no engagement id.

Revision ID: fc100001ce01
Revises: fb100001ce01
Create Date: 2026-12-03 15:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "fc100001ce01"
down_revision: str | None = "fb100001ce01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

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


def _engagement_fk() -> sa.Column:
    return sa.Column(
        "engagement_id",
        UUID(as_uuid=True),
        sa.ForeignKey("identity.engagements.id"),
        nullable=False,
    )


def _ts(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if not nullable else None,
        nullable=nullable,
    )


def _grant(table: str, privileges: str) -> None:
    op.execute(f"GRANT {privileges} ON accounting_sync.{table} TO {_APP_ROLE}")


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE accounting_sync.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE accounting_sync.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY "
        f"{table}_engagement_member_only ON accounting_sync.{table} "
        f"USING ({_membership_check(table)})"
    )


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS accounting_sync")
    op.execute("GRANT USAGE ON SCHEMA accounting_sync TO auditmind_app")

    op.create_table(
        "oauth_states",
        sa.Column("state", sa.String(64), primary_key=True),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("actor_id", UUID(as_uuid=True), nullable=False),
        sa.Column("code_verifier", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Boolean(), nullable=False, server_default="false"),
        _ts("created_at"),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_oauth_states_engagement_id", "oauth_states", ["engagement_id"],
        schema="accounting_sync",
    )
    _grant("oauth_states", "SELECT, INSERT, UPDATE")
    _rls("oauth_states")

    op.create_table(
        "connections",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("tenant_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("scopes", JSONB, nullable=False, server_default="[]"),
        sa.Column("status", sa.String(32), nullable=False, server_default="not_connected"),
        sa.Column("is_demo_company", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("is_sandbox", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("access_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("calls_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calls_date", sa.Date(), nullable=True),
        sa.Column("resource_watermarks", JSONB, nullable=False, server_default="{}"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "engagement_id", "provider", "tenant_id",
            name="uq_connections_engagement_provider_tenant",
        ),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_connections_engagement_id", "connections", ["engagement_id"],
        schema="accounting_sync",
    )
    op.create_index(
        "ix_connections_tenant_id", "connections", ["tenant_id"],
        schema="accounting_sync",
    )
    _grant("connections", "SELECT, INSERT, UPDATE")
    _rls("connections")

    op.create_table(
        "tokens",
        sa.Column(
            "connection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("accounting_sync.connections.id"),
            primary_key=True,
        ),
        sa.Column("access_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("refresh_token_ciphertext", sa.Text(), nullable=False),
        sa.Column("access_token_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refresh_token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
        ),
        schema="accounting_sync",
    )
    _grant("tokens", "SELECT, INSERT, UPDATE, DELETE")
    op.execute("ALTER TABLE accounting_sync.tokens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE accounting_sync.tokens FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tokens_engagement_member_only ON accounting_sync.tokens "
        "USING ("
        "EXISTS ("
        "SELECT 1 FROM accounting_sync.connections c "
        "JOIN identity.engagement_members em ON em.engagement_id = c.engagement_id "
        "WHERE c.id = tokens.connection_id "
        "AND em.user_id = current_setting('app.current_user_id', true)::uuid"
        ")"
        ")"
    )

    op.create_table(
        "sync_runs",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column(
            "connection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("accounting_sync.connections.id"),
            nullable=False,
        ),
        sa.Column("trigger", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("resource_results", JSONB, nullable=False, server_default="[]"),
        sa.Column("reconciliation", JSONB, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("triggered_by", UUID(as_uuid=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_sync_runs_engagement_id", "sync_runs", ["engagement_id"],
        schema="accounting_sync",
    )
    _grant("sync_runs", "SELECT, INSERT, UPDATE")
    _rls("sync_runs")

    op.create_table(
        "synced_records",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column(
            "connection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("accounting_sync.connections.id"),
            nullable=False,
        ),
        sa.Column("resource", sa.String(32), nullable=False),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("updated_at_provider", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", JSONB, nullable=False, server_default="{}"),
        sa.Column("sync_run_id", UUID(as_uuid=True), nullable=True),
        _ts("created_at"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "connection_id",
            "resource",
            "provider_id",
            name="uq_synced_records_connection_resource_provider",
        ),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_synced_records_connection_id",
        "synced_records",
        ["connection_id"],
        schema="accounting_sync",
    )
    _grant("synced_records", "SELECT, INSERT, UPDATE")
    _rls("synced_records")

    op.create_table(
        "monitoring_runs",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column(
            "connection_id",
            UUID(as_uuid=True),
            sa.ForeignKey("accounting_sync.connections.id"),
            nullable=False,
        ),
        sa.Column("sync_run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("new_anomaly_ids", JSONB, nullable=False, server_default="[]"),
        sa.Column("cost_of_waiting", JSONB, nullable=False, server_default="{}"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_monitoring_runs_engagement_id",
        "monitoring_runs",
        ["engagement_id"],
        schema="accounting_sync",
    )
    _grant("monitoring_runs", "SELECT, INSERT, UPDATE")
    _rls("monitoring_runs")

    op.create_table(
        "monitoring_digests",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        _ts("generated_at"),
        sa.Column("generated_by", UUID(as_uuid=True), nullable=True),
        sa.Column("items", JSONB, nullable=False, server_default="[]"),
        sa.Column("total_open", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("overflow_count", sa.Integer(), nullable=False, server_default="0"),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_monitoring_digests_engagement_id",
        "monitoring_digests",
        ["engagement_id"],
        schema="accounting_sync",
    )
    _grant("monitoring_digests", "SELECT, INSERT")
    _rls("monitoring_digests")

    op.create_table(
        "sync_jobs",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("connection_id", UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("interval_hours", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        _ts("created_at"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
        ),
        schema="accounting_sync",
    )
    op.create_index(
        "ix_sync_jobs_engagement_id", "sync_jobs", ["engagement_id"],
        schema="accounting_sync",
    )
    op.create_index("ix_sync_jobs_status", "sync_jobs", ["status"], schema="accounting_sync")
    _grant("sync_jobs", "SELECT, INSERT, UPDATE")
    _rls("sync_jobs")


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS sync_jobs_engagement_member_only ON accounting_sync.sync_jobs"
    )
    op.drop_table("sync_jobs", schema="accounting_sync")
    op.execute(
        "DROP POLICY IF EXISTS monitoring_digests_engagement_member_only "
        "ON accounting_sync.monitoring_digests"
    )
    op.drop_table("monitoring_digests", schema="accounting_sync")
    op.execute(
        "DROP POLICY IF EXISTS monitoring_runs_engagement_member_only "
        "ON accounting_sync.monitoring_runs"
    )
    op.drop_table("monitoring_runs", schema="accounting_sync")
    op.execute(
        "DROP POLICY IF EXISTS synced_records_engagement_member_only "
        "ON accounting_sync.synced_records"
    )
    op.drop_table("synced_records", schema="accounting_sync")
    op.execute(
        "DROP POLICY IF EXISTS sync_runs_engagement_member_only ON accounting_sync.sync_runs"
    )
    op.drop_table("sync_runs", schema="accounting_sync")
    op.execute("DROP POLICY IF EXISTS tokens_engagement_member_only ON accounting_sync.tokens")
    op.drop_table("tokens", schema="accounting_sync")
    op.execute(
        "DROP POLICY IF EXISTS connections_engagement_member_only "
        "ON accounting_sync.connections"
    )
    op.drop_table("connections", schema="accounting_sync")
    op.execute(
        "DROP POLICY IF EXISTS oauth_states_engagement_member_only "
        "ON accounting_sync.oauth_states"
    )
    op.drop_table("oauth_states", schema="accounting_sync")
