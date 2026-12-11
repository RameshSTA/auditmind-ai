"""Xero API limits — the verified numbers, as pure domain rules.

Source: Xero Developer FAQ "Limits", verified live 2026-12-03 (see the
research report, Q2b): 5 concurrent requests, 60 calls/minute, 1,000 calls/day
per organisation on the free/Starter tier (5,000/day on higher plans),
10,000 calls/minute per app; 429 responses carry a ``Retry-After`` header;
``X-DayLimit-Remaining`` reports the remaining daily budget; pagination is
max 1,000 records/page; Xero's own guidance is ~50 nodes per request.

Nothing here touches the network: the tracker is a value object the service
loads from the connection row, the client updates per call, and the service
persists after the run — so the daily budget survives a process restart.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from auditmind_api.xero_sync.domain.entities import XeroTier

MAX_CONCURRENT_REQUESTS = 5
CALLS_PER_MINUTE_PER_ORG = 60
CALLS_PER_MINUTE_PER_APP = 10_000
DAILY_CALLS_STARTER = 1_000
DAILY_CALLS_HIGHER_PLANS = 5_000
MAX_PAGE_SIZE = 1_000
RECOMMENDED_BATCH_SIZE = 50
MAX_429_RETRIES = 3
MAX_JOB_RETRIES = 5

#: Token lifetimes, Xero docs: access tokens 30 minutes, refresh tokens 60 days.
ACCESS_TOKEN_TTL_SECONDS = 30 * 60
REFRESH_TOKEN_TTL_DAYS = 60
#: Refresh early so a sync never starts on a token that dies mid-run.
REFRESH_EARLY_SECONDS = 300


def daily_limit_for_tier(tier: XeroTier) -> int:
    """Daily call budget for one organisation. Unknown tier is treated as
    Starter (1,000/day) — the conservative choice, since overshooting the
    daily cap fails the whole day's syncs."""
    if tier in (XeroTier.STANDARD, XeroTier.PREMIUM):
        return DAILY_CALLS_HIGHER_PLANS
    return DAILY_CALLS_STARTER


def retry_delay_seconds(*, attempt: int, retry_after: int | None) -> float:
    """Delay before retrying a 429. Xero's ``Retry-After`` wins when present
    (clamped to 1–300 s); otherwise exponential backoff 2^attempt seconds,
    capped at 60 s. ``attempt`` is 0-based (first retry after the first 429)."""
    if retry_after is not None:
        return float(min(max(retry_after, 1), 300))
    return float(min(2**attempt, 60))


def job_backoff_delay_minutes(retry_count: int) -> int:
    """Scheduled-job backoff: 2^retries minutes, capped at 60 — the same
    rule the embedding jobs established (see the d3a70006de06 migration)."""
    return int(min(2**retry_count, 60))


@dataclass
class RateLimitTracker:
    """In-memory half of the rate-limit state; the daily count is persisted
    on the connection row, the minute window lives only for the run (a
    restart resets it, which can only *under*-count the minute window — the
    safe direction is enforced by the persisted daily count and Xero's own
    429s). ``now`` is injectable so tests drive the clock."""

    daily_calls_used: int = 0
    daily_calls_date: date | None = None
    minute_window_start: datetime | None = None
    minute_calls_used: int = 0

    def _roll_day(self, now: datetime) -> None:
        today = now.date()
        if self.daily_calls_date != today:
            self.daily_calls_date = today
            self.daily_calls_used = 0

    def _roll_minute(self, now: datetime) -> None:
        window_start = now.replace(second=0, microsecond=0)
        if self.minute_window_start != window_start:
            self.minute_window_start = window_start
            self.minute_calls_used = 0

    def remaining_today(self, now: datetime, tier: XeroTier) -> int:
        self._roll_day(now)
        return max(daily_limit_for_tier(tier) - self.daily_calls_used, 0)

    def can_call(self, now: datetime, tier: XeroTier) -> bool:
        """True when both the per-minute and the daily budget allow one more
        call. A minute-window overrun is a *wait*, a daily overrun is a
        *stop* — the caller distinguishes them via ``seconds_until_minute_reset``."""
        self._roll_day(now)
        self._roll_minute(now)
        return (
            self.minute_calls_used < CALLS_PER_MINUTE_PER_ORG
            and self.daily_calls_used < daily_limit_for_tier(tier)
        )

    def seconds_until_minute_reset(self, now: datetime) -> float:
        """How long to wait for the per-minute window to roll over (0 when a
        call is allowed right now)."""
        self._roll_minute(now)
        if self.minute_calls_used < CALLS_PER_MINUTE_PER_ORG:
            return 0.0
        assert self.minute_window_start is not None
        next_window = self.minute_window_start + timedelta(minutes=1)
        return max((next_window - now).total_seconds(), 0.0)

    def record_call(self, now: datetime) -> None:
        """Records one completed call against both windows."""
        self._roll_day(now)
        self._roll_minute(now)
        self.minute_calls_used += 1
        self.daily_calls_used += 1

    def apply_day_limit_remaining(
        self, now: datetime, *, tier: XeroTier, day_limit_remaining: int
    ) -> None:
        """Reconciles the persisted daily count with Xero's
        ``X-DayLimit-Remaining`` header: used = limit - remaining. The header
        is Xero's count, so it wins over the local counter (which can drift
        when another app shares the organisation's budget)."""
        self._roll_day(now)
        limit = daily_limit_for_tier(tier)
        self.daily_calls_used = max(limit - day_limit_remaining, 0)


def utcnow() -> datetime:
    return datetime.now(UTC)
