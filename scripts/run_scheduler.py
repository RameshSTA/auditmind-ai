#!/usr/bin/env python3
"""Scheduler entry point — the thing that actually executes scheduled jobs.

The job tables (``xero_sync.sync_jobs``, ``accounting_sync.sync_jobs``) are
the queues; this script is the only unattended process that runs them, plus
the weekly retention pass. One pass = due Xero jobs + due QuickBooks/MYOB
jobs + retention when it is due (last success + 168h). A Postgres advisory lock makes the pass
single-instance: a second scheduler skips while the first holds it. Every outcome is
recorded in ``scheduler.job_runs`` — the run-history view the frontend
shows.

Why this script needs a user id: every scheduled-job table carries
engagement-member RLS (``FORCE``), and the database enforces "a user can
only see their own rows" from the ``app.current_user_id`` session setting.
An unattended process has no JWT, so it acts as one named user — the
operator's own user id, from ``AUDITMIND_SCHEDULER_USER_ID`` — and the RLS
policies then limit the pass to exactly that user's engagements, the same
as if that user had pressed "run due" in the UI. The script refuses to run
without it: a scheduler that silently sees zero jobs would report success
while doing nothing.

Usage:
  apps/api/.venv/bin/python scripts/run_scheduler.py --once
  apps/api/.venv/bin/python scripts/run_scheduler.py --loop
  apps/api/.venv/bin/python scripts/run_scheduler.py --loop --interval-seconds 3600
  apps/api/.venv/bin/python scripts/run_scheduler.py --once --engagement-id <uuid>

Environment:
  AUDITMIND_SCHEDULER_USER_ID — required, the UUID of the user the pass
    runs as (a member of the engagements to sync).
  AUDITMIND_RETENTION_DATABASE_URL — required for the retention pass (the
    maintenance-role DSN); when unset, retention records a failed run and
    the sync/digest jobs still run.
  All other AUDITMIND_* settings as for the API (database credentials,
    provider OAuth credentials — syncs refuse cleanly per provider when
    their credentials are absent).

Enable it on macOS (see docs/scheduled-jobs-quickbooks-myob-wave-c.md):
copy ``infra/com.auditmind.scheduler.plist`` to
``~/Library/LaunchAgents/``, edit the paths to the checkout, then
``launchctl load ~/Library/LaunchAgents/com.auditmind.scheduler.plist``.
It runs ``--once`` every hour; a cron equivalent is in the docs.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "apps" / "api" / "src"))

from auditmind_api.composition.scheduler_wiring import build_scheduler_service
from auditmind_api.shared.database import get_engine, get_session_factory, set_rls_user_context
from auditmind_api.shared.leader_lock import leader_lock
from auditmind_api.shared.settings import get_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one scheduler pass (due sync/digest jobs + retention "
        "when due), or loop doing so on an interval."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--once",
        action="store_true",
        help="Run exactly one pass, then exit.",
    )
    mode.add_argument(
        "--loop",
        action="store_true",
        help="Run passes forever, sleeping between them.",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=3600,
        help="Sleep between passes in --loop mode (default 3600 = 1 hour).",
    )
    parser.add_argument(
        "--engagement-id",
        default=None,
        help="Run due jobs for one engagement only. Default: every engagement "
        "the scheduler user is a member of.",
    )
    return parser


SCHEDULER_LOCK_NAME = "auditmind:scheduler"


async def _run_pass(*, engagement_id: str | None) -> int:
    """One pass, but only if this process is the leader. A second scheduler instance (another
    replica, a doubled launchd job, a manual run during a loop) skips instead of running the same
    due jobs twice."""
    async with leader_lock(get_engine(), SCHEDULER_LOCK_NAME) as is_leader:
        if not is_leader:
            print(
                f"{datetime.now(UTC).isoformat()} another scheduler instance holds the "
                "lock; skipping this pass"
            )
            return 0
        return await _run_locked_pass(engagement_id=engagement_id)


async def _run_locked_pass(*, engagement_id: str | None) -> int:
    user_id = os.environ.get("AUDITMIND_SCHEDULER_USER_ID")
    if not user_id:
        print(
            "AUDITMIND_SCHEDULER_USER_ID is not set. The scheduler runs as "
            "one named user (a member of the engagements to sync) so the "
            "engagement-member RLS policies limit the pass to that user's "
            "engagements. Refusing to run — without it this pass would "
            "silently see zero jobs.",
            file=sys.stderr,
        )
        return 2
    settings = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        await set_rls_user_context(session, user_id=user_id)
        service = build_scheduler_service(session=session, settings=settings)
        result = await service.run_due(engagement_id=engagement_id)
        await session.commit()
    now = datetime.now(UTC).isoformat()
    for outcome in result.outcomes:
        print(
            f"{now} {outcome.kind.value} {outcome.engagement_id} "
            f"{outcome.status.value}: {outcome.detail}"
        )
    if result.retention_run is not None:
        run = result.retention_run
        print(
            f"{now} retention {run.status.value}: {run.detail or run.error or ''}"
        )
    else:
        print(f"{now} retention: not due")
    if not result.outcomes and result.retention_run is None:
        print(f"{now} no due jobs")
    failed = [
        o for o in result.outcomes if o.status.value == "failed"
    ] + (
        [result.retention_run]
        if result.retention_run is not None
        and result.retention_run.status.value == "failed"
        else []
    )
    return 1 if failed else 0


async def _main(args: argparse.Namespace) -> int:
    if args.once:
        return await _run_pass(engagement_id=args.engagement_id)
    while True:
        await _run_pass(engagement_id=args.engagement_id)
        await asyncio.sleep(args.interval_seconds)


def main() -> int:
    args = build_parser().parse_args()
    try:
        return asyncio.run(_main(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
