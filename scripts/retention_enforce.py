#!/usr/bin/env python3
"""Retention enforcement for the audit trail — the scheduled job that deletes
expired audit events.

The per-engagement retention setting (default 7 years, 1–10 configurable in
Governance) is the source of truth; this job is the only thing that acts on
it. For each engagement it deletes events older than the setting and writes
a hash-chained ``audit.retention_truncated`` marker naming the deleted count,
the cutoff, and the newest deleted entry's hash, so chain verification can
tell a documented deletion from tampering.

Why a separate script, not an API endpoint: the application role deliberately
has no DELETE grant on ``audit_trail.events`` (see the migration), and the
application repository port has no delete method at all. This job connects
under a dedicated maintenance role that does hold the grant — and because the
table has FORCE row-level security, that role must also bypass RLS, or it
would silently see zero rows. The script refuses to run unless the connected
role has BYPASSRLS, so a misconfigured credential fails loudly instead of
reporting "nothing to delete".

Setup (run once, as a Postgres superuser):

    CREATE ROLE auditmind_retention WITH LOGIN PASSWORD '<redacted>' BYPASSRLS;
    GRANT USAGE ON SCHEMA audit_trail TO auditmind_retention;
    GRANT SELECT, INSERT, DELETE ON audit_trail.events TO auditmind_retention;
    GRANT SELECT ON audit_trail.retention_settings TO auditmind_retention;

Usage:
  apps/api/.venv/bin/python scripts/retention_enforce.py --dry-run
  apps/api/.venv/bin/python scripts/retention_enforce.py --apply
  apps/api/.venv/bin/python scripts/retention_enforce.py --apply --engagement-id <uuid>
  apps/api/.venv/bin/python scripts/retention_enforce.py --apply --export-dir ./retention-archive

Environment:
  AUDITMIND_RETENTION_DATABASE_URL — required, a full ``postgresql+asyncpg://``
  URL for the maintenance role above. There is deliberately no fallback to
  the application's DSN: the application role cannot delete, and silently
  falling back to it would make every run a no-op.

Schedule it (example, weekly on Sundays at 03:00):
  0 3 * * 0 /path/to/apps/api/.venv/bin/python /path/to/scripts/retention_enforce.py --apply

``--export-dir`` archives the rows deleted from each engagement as one
JSONL file per engagement (``<engagement_id>.jsonl``) before deleting them,
so the expired history is preserved outside the live trail.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "apps" / "api" / "src"))

from auditmind_api.audit_trail.application.services import (
    AuditTrailService,
    _years_ago,
)
from auditmind_api.audit_trail.infrastructure.repository import (
    PostgresAuditEventRepository,
    PostgresAuditTrailMaintenanceRepository,
)
from auditmind_api.audit_trail.infrastructure.retention_repository import (
    PostgresRetentionSettingsRepository,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Delete expired audit-trail events per each engagement's "
        "retention setting (default 7 years)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Count what would be deleted, delete nothing (the default).",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete. Without it the run is a dry run: counts only, "
        "deletes nothing, writes no marker.",
    )
    parser.add_argument(
        "--engagement-id",
        action="append",
        default=[],
        dest="engagement_ids",
        help="Enforce one engagement only (repeatable). Default: every "
        "engagement with audit events.",
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=None,
        help="With --apply, archive the deleted rows as one JSONL file per "
        "engagement under this directory before deleting them.",
    )
    return parser


async def _check_bypassrls(session: AsyncSession) -> None:
    """Refuses to run unless the connected role bypasses RLS — without it
    the job would silently see zero rows and report nothing to delete."""
    row = (
        await session.execute(
            text(
                "SELECT rolbypassrls FROM pg_roles "
                "WHERE rolname = current_user"
            )
        )
    ).one_or_none()
    if row is None or not row[0]:
        raise RuntimeError(
            "The retention database role must have BYPASSRLS (audit_trail.events "
            "has FORCE row-level security): CREATE/ALTER ROLE auditmind_retention "
            "WITH BYPASSRLS, and grant it DELETE on audit_trail.events. Refusing "
            "to run — without it this job would silently see zero rows."
        )


def _event_to_json(event: object) -> dict[str, object]:
    from auditmind_api.audit_trail.domain.entities import AuditEvent

    assert isinstance(event, AuditEvent)
    return {
        "id": event.id,
        "engagement_id": event.engagement_id,
        "actor_type": event.actor_type.value,
        "actor_id": event.actor_id,
        "action": event.action,
        "subject_type": event.subject_type,
        "subject_id": event.subject_id,
        "before_state": event.before_state,
        "after_state": event.after_state,
        "occurred_at": event.occurred_at.isoformat(),
        "prev_hash": event.prev_hash,
        "entry_hash": event.entry_hash,
    }


async def _run(args: argparse.Namespace) -> int:
    database_url = os.environ.get("AUDITMIND_RETENTION_DATABASE_URL")
    if not database_url:
        print(
            "AUDITMIND_RETENTION_DATABASE_URL is not set. It must be a "
            "postgresql+asyncpg:// URL for the maintenance role "
            "(auditmind_retention) — there is no fallback to the application "
            "DSN, because the application role cannot delete.",
            file=sys.stderr,
        )
        return 2
    if args.export_dir is not None and not args.apply:
        print("--export-dir only archives rows that are actually deleted; "
              "it has no effect on a dry run.", file=sys.stderr)
        return 2

    engine = create_async_engine(database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            await _check_bypassrls(session)
            maintenance = PostgresAuditTrailMaintenanceRepository(session)
            if args.engagement_ids:
                engagement_ids = list(args.engagement_ids)
            else:
                engagement_ids = await maintenance.list_engagement_ids()
            total_deleted = 0
            for engagement_id in engagement_ids:
                service = AuditTrailService(
                    event_repository=PostgresAuditEventRepository(session),
                    retention_repository=PostgresRetentionSettingsRepository(session),
                    maintenance_repository=maintenance,
                )
                if args.apply and args.export_dir is not None:
                    setting = await service.get_retention(engagement_id)
                    cutoff = _years_ago(datetime.now(UTC), setting.retain_years)
                    # Export-then-delete has no gap: only rows with
                    # occurred_at < cutoff are deleted, and any such row
                    # already existed when listed (new rows are stamped now).
                    expired = await maintenance.list_older_than(
                        engagement_id, cutoff
                    )
                    if expired:
                        args.export_dir.mkdir(parents=True, exist_ok=True)
                        path = args.export_dir / f"{engagement_id}.jsonl"
                        with path.open("w", encoding="utf-8") as handle:
                            for event in expired:
                                handle.write(
                                    json.dumps(_event_to_json(event)) + "\n"
                                )
                        print(f"{engagement_id}: archived {len(expired)} "
                              f"expired events to {path}")
                result = await service.enforce_retention(
                    engagement_id=engagement_id, dry_run=not args.apply
                )
                await session.commit()
                total_deleted += result.deleted_count
                verb = "would delete" if not args.apply else "deleted"
                print(
                    f"{engagement_id}: retain {result.retain_years}y, cutoff "
                    f"{result.cutoff.date().isoformat()}, expired "
                    f"{result.expired_count}, {verb} {result.deleted_count}"
                    + (" (truncation marker written)"
                       if result.truncated else "")
                )
            print(
                f"{'DRY RUN — ' if not args.apply else ''}"
                f"done: {len(engagement_ids)} engagement(s), "
                f"{total_deleted} event(s) deleted."
            )
            return 0
    finally:
        await engine.dispose()


def main() -> int:
    args = build_parser().parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
