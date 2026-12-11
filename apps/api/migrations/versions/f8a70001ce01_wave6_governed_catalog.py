"""Wave 6 — Databricks-style governed evidence + model catalog, Postgres-sized.

Revision ID: f8a70001ce01
Revises: f7a70001ce01
Create Date: 2026-12-03

Five tables in the existing ``catalog`` schema (Unity Catalog pattern, Postgres
cost — no Databricks, no Spark):

* ``catalog.assets`` — every governed asset is a named, permissioned,
  lineage-tracked object: document, table, model (LLM or fraud ensemble),
  prompt, finding, report, skill, eval run, job run, ask answer. ``owner`` is
  the accountable person (a user id or a name); ``read_roles`` /
  ``write_roles`` are the engagement roles allowed to read / change it
  (empty read_roles means "every engagement member", the same default the
  dataset catalog already uses). ``source_table`` / ``source_id`` link the
  asset to the row it governs, when one exists.
* ``catalog.asset_lineage`` — parent → child edges between assets
  (source → chunk → retrieval → finding → report), append-only.
* ``catalog.asset_versions`` — the immutable versioned evidence store:
  one row per version of an asset, each carrying a JSON snapshot, a content
  hash and a per-asset SHA-256 hash chain (``prev_hash`` → ``entry_hash``,
  same construction as the audit trail's chain, genesis ``"0" * 64``).
  History is never mutated; a correction is a new version whose
  ``supersedes_version_id`` points at the version it replaces. Time-travel
  queries read the version effective at a timestamp. Append-only
  (SELECT/INSERT grants only).
* ``catalog.scheduled_jobs`` — scheduled ingestion / Xero sync /
  monitoring / eval jobs: name, kind, cron-style schedule, enabled flag.
  No new scheduler service — these definitions drive the existing Wave 2
  job machinery; the catalog only records the schedule and the runs.
* ``catalog.job_runs`` — one row per job execution (attempt, status,
  duration, error, whether an alert was sent). Retries are new rows with
  a higher attempt number. Append-only (SELECT/INSERT grants only).

RLS is the standard engagement-member policy on every table; the app role
gets the least privilege each table needs.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
revision: str = "f8a70001ce01"
down_revision: str | None = "f7a70001ce01"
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
        "assets",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("asset_type", sa.Text(), nullable=False, index=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("source_table", sa.Text(), nullable=True),
        sa.Column("source_id", UUID(as_uuid=True), nullable=True),
        sa.Column("owner", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("read_roles", JSONB, nullable=False, server_default="[]"),
        sa.Column("write_roles", JSONB, nullable=False, server_default="[]"),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _ts("created_at"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="catalog",
    )
    op.create_index(
        "ix_catalog_assets_engagement_name",
        "assets",
        ["engagement_id", "name"],
        schema="catalog",
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON catalog.assets TO auditmind_app")
    op.execute("ALTER TABLE catalog.assets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.assets FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY assets_engagement_member_only ON catalog.assets "
        f"USING ({_membership_check('catalog.assets')})"
    )

    op.create_table(
        "asset_lineage",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column(
            "parent_asset_id",
            UUID(as_uuid=True),
            sa.ForeignKey("catalog.assets.id"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "child_asset_id",
            UUID(as_uuid=True),
            sa.ForeignKey("catalog.assets.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("relation", sa.Text(), nullable=False),
        _ts("created_at"),
        sa.UniqueConstraint(
            "parent_asset_id", "child_asset_id", "relation",
            name="uq_catalog_asset_lineage_edge",
        ),
        schema="catalog",
    )
    # Append-only: lineage is evidence — SELECT/INSERT only, no UPDATE/DELETE.
    op.execute("GRANT SELECT, INSERT ON catalog.asset_lineage TO auditmind_app")
    op.execute("ALTER TABLE catalog.asset_lineage ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.asset_lineage FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY asset_lineage_engagement_member_only ON catalog.asset_lineage "
        f"USING ({_membership_check('catalog.asset_lineage')})"
    )

    op.create_table(
        "asset_versions",
        _uuid_pk(),
        sa.Column(
            "asset_id",
            UUID(as_uuid=True),
            sa.ForeignKey("catalog.assets.id"),
            nullable=False,
            index=True,
        ),
        _engagement_fk(),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("prev_hash", sa.Text(), nullable=False),
        sa.Column("entry_hash", sa.Text(), nullable=False),
        sa.Column(
            "supersedes_version_id",
            UUID(as_uuid=True),
            sa.ForeignKey("catalog.asset_versions.id"),
            nullable=True,
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _ts("created_at"),
        sa.UniqueConstraint(
            "asset_id", "version_no", name="uq_catalog_asset_versions_asset_version"
        ),
        schema="catalog",
    )
    # Append-only: versions are immutable — SELECT/INSERT only.
    op.execute("GRANT SELECT, INSERT ON catalog.asset_versions TO auditmind_app")
    op.execute("ALTER TABLE catalog.asset_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.asset_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY asset_versions_engagement_member_only ON catalog.asset_versions "
        f"USING ({_membership_check('catalog.asset_versions')})"
    )

    op.create_table(
        "scheduled_jobs",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False, index=True),
        sa.Column("schedule", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _ts("created_at"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="catalog",
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON catalog.scheduled_jobs TO auditmind_app")
    op.execute("ALTER TABLE catalog.scheduled_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.scheduled_jobs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY scheduled_jobs_engagement_member_only ON catalog.scheduled_jobs "
        f"USING ({_membership_check('catalog.scheduled_jobs')})"
    )

    op.create_table(
        "job_runs",
        _uuid_pk(),
        _engagement_fk(),
        sa.Column(
            "job_id",
            UUID(as_uuid=True),
            sa.ForeignKey("catalog.scheduled_jobs.id"),
            nullable=True,
            index=True,
        ),
        sa.Column("kind", sa.Text(), nullable=False, index=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("alert_sent", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("identity.users.id"),
            nullable=True,
        ),
        _ts("started_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        schema="catalog",
    )
    # Append-only: a run is a measurement, never edited — SELECT/INSERT only.
    op.execute("GRANT SELECT, INSERT ON catalog.job_runs TO auditmind_app")
    op.execute("ALTER TABLE catalog.job_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE catalog.job_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY job_runs_engagement_member_only ON catalog.job_runs "
        f"USING ({_membership_check('catalog.job_runs')})"
    )


def downgrade() -> None:
    for table, policy in (
        ("job_runs", "job_runs_engagement_member_only"),
        ("scheduled_jobs", "scheduled_jobs_engagement_member_only"),
        ("asset_versions", "asset_versions_engagement_member_only"),
        ("asset_lineage", "asset_lineage_engagement_member_only"),
        ("assets", "assets_engagement_member_only"),
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON catalog.{table}")
        op.drop_table(table, schema="catalog")
