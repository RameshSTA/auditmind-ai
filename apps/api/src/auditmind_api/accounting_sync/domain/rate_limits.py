"""Rate limits for QuickBooks Online and MYOB — the verified numbers, as
pure domain rules.

QuickBooks Online (source: Intuit's own "API call limits and throttling"
article, help.developer.intuit.com, read via search 3 Dec 2026, plus
Intuit's "QuickBooks Online API Best Practices" article):
- 500 requests/minute per realm ID.
- 10 concurrent requests in one second per realm ID and app.
- 40 batch requests/minute per realm ID; max 30 payloads per batch.
- A throttled request returns HTTP 429; Intuit's instruction is to wait
  60 seconds before retrying. 429s carry a ``Retry-After`` header when
  applicable.
- Query responses return at most 1,000 entities; requests over 120 seconds
  time out.
- Resource-intensive (report) endpoints at 200 requests/minute is reported
  by several secondary guides but does NOT appear in Intuit's limits article
  read here, so it is enforced as ``REPORT_CALLS_PER_MINUTE_UNVERIFIED``
  and labelled unverified in code and docs — re-verify against Intuit's
  docs before treating it as a guarantee.
- Since November 2025 reads are also metered monthly under Intuit's App
  Partner Program (500,000 CorePlus calls/month on the Builder tier); this
  codebase does not enforce a monthly budget because the deployment's tier
  is unknown — the per-minute/per-second trackers are the enforced limits,
  and the monthly meter is documented in docs, not silently assumed.

MYOB Business API (source: MYOB's own API error documentation,
developer.myob.com/api/myob-business-api/api-overview/error-messages/,
and MYOB community support threads, read via search 3 Dec 2026):
- Default 8 API calls per second per API key, 1,000,000 calls per day per
  API key. The limits apply per API key, not per company file.
- The rate-limit signal is HTTP **403** with a ``RateLimitError``
  ("API key has exceeded the per-second rate limit" / "...daily rate
  limit") — NOT 429. The client treats that 403 as rate-limited and backs
  off; a 429 is honoured the same way if MYOB ever returns one.
- MYOB's full Business API reference is behind a developer login, so the
  endpoint list in ``domain/sync.py`` is marked per-endpoint with how it
  was verified; the numbers above are the enforced limits.

Nothing here touches the network: the tracker is a value object the service
loads from the connection row, the client updates per call, and the service
persists after the run — so the daily budget survives a process restart.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from auditmind_api.accounting_sync.domain.entities import Provider

# --- QuickBooks Online (Intuit) -------------------------------------------
QB_CALLS_PER_MINUTE_PER_REALM = 500
QB_CALLS_PER_SECOND_PER_REALM_APP = 10
QB_MAX_CONCURRENT_PER_REALM = 10
QB_BATCH_CALLS_PER_MINUTE = 40
QB_BATCH_MAX_PAYLOADS = 30
QB_MAX_QUERY_RESULTS = 1_000
#: Reported by secondary guides only — NOT in Intuit's limits article read
#: here. Enforced conservatively, labelled unverified: re-verify against
#: Intuit's docs before treating it as a guarantee.
QB_REPORT_CALLS_PER_MINUTE_UNVERIFIED = 200
QB_ACCESS_TOKEN_TTL_SECONDS = 3_600
#: Intuit returns ``x_refresh_token_expires_in`` on the token response; this
#: is the fallback when it is absent (Intuit's documented refresh-token
#: lifetime was 100 days; newer Intuit material describes rotation every
#: 24 hours with a longer maximum — the response value wins when present).
QB_REFRESH_TOKEN_TTL_DAYS_FALLBACK = 100

# --- MYOB Business API -----------------------------------------------------
MYOB_CALLS_PER_SECOND_PER_KEY = 8
MYOB_CALLS_PER_DAY_PER_KEY = 1_000_000
MYOB_MAX_PAGE_SIZE = 400
#: MYOB access tokens live 20 minutes (1,200 s) per MYOB's OAuth docs; the
#: service uses the token response's ``expires_in`` when present.
MYOB_ACCESS_TOKEN_TTL_SECONDS_FALLBACK = 1_200

MAX_429_RETRIES = 3
MAX_JOB_RETRIES = 5
#: Intuit's instruction on a 429: wait 60 seconds before retrying.
QB_THROTTLE_WAIT_SECONDS = 60

#: Refresh early so a sync never starts on a token that dies mid-run.
REFRESH_EARLY_SECONDS = 300


def retry_delay_seconds(*, attempt: int, retry_after: int | None) -> float:
    """Delay before retrying a throttled response. The provider's
    ``Retry-After`` wins when present (clamped to 1–300 s); otherwise
    exponential backoff 2^attempt seconds, capped at 60 s. ``attempt`` is
    0-based (first retry after the first throttle response)."""
    if retry_after is not None:
        return float(min(max(retry_after, 1), 300))
    return float(min(2**attempt, 60))


def job_backoff_delay_minutes(retry_count: int) -> int:
    """Scheduled-job backoff: 2^retries minutes, capped at 60 — the same
    rule the embedding jobs established."""
    return int(min(2**retry_count, 60))


@dataclass
class RateLimitTracker:
    """In-memory half of the rate-limit state; the call count is persisted
    on the connection row, the second/minute windows live only for the run
    (a restart resets them, which can only *under*-count the short window —
    the safe direction is enforced by the persisted daily count and the
    provider's own throttle responses). ``now`` is injectable so tests
    drive the clock."""

    provider: Provider
    calls_used: int = 0
    calls_date: date | None = None
    second_window_start: datetime | None = None
    second_calls_used: int = 0
    minute_window_start: datetime | None = None
    minute_calls_used: int = 0
    report_minute_window_start: datetime | None = None
    report_minute_calls_used: int = 0

    def _roll_day(self, now: datetime) -> None:
        today = now.date()
        if self.calls_date != today:
            self.calls_date = today
            self.calls_used = 0

    def _roll_second(self, now: datetime) -> None:
        window_start = now.replace(microsecond=0)
        if self.second_window_start != window_start:
            self.second_window_start = window_start
            self.second_calls_used = 0

    def _roll_minute(self, now: datetime) -> None:
        window_start = now.replace(second=0, microsecond=0)
        if self.minute_window_start != window_start:
            self.minute_window_start = window_start
            self.minute_calls_used = 0

    def _roll_report_minute(self, now: datetime) -> None:
        window_start = now.replace(second=0, microsecond=0)
        if self.report_minute_window_start != window_start:
            self.report_minute_window_start = window_start
            self.report_minute_calls_used = 0

    @property
    def _per_second_limit(self) -> int:
        if self.provider is Provider.QUICKBOOKS:
            return QB_CALLS_PER_SECOND_PER_REALM_APP
        return MYOB_CALLS_PER_SECOND_PER_KEY

    @property
    def _per_minute_limit(self) -> int:
        if self.provider is Provider.QUICKBOOKS:
            return QB_CALLS_PER_MINUTE_PER_REALM
        # MYOB has no per-minute limit — the per-second limit (8/s = 480/min)
        # is the binding one; the minute tracker still records calls.
        return MYOB_CALLS_PER_SECOND_PER_KEY * 60

    @property
    def _daily_limit(self) -> int | None:
        if self.provider is Provider.MYOB:
            return MYOB_CALLS_PER_DAY_PER_KEY
        # QuickBooks has no daily limit — only the monthly CorePlus meter,
        # which this codebase does not enforce (deployment tier unknown).
        return None

    def remaining_today(self, now: datetime) -> int | None:
        """Remaining daily budget, or ``None`` when the provider has no
        daily limit (QuickBooks)."""
        limit = self._daily_limit
        if limit is None:
            return None
        self._roll_day(now)
        return max(limit - self.calls_used, 0)

    def can_call(self, now: datetime, *, is_report: bool = False) -> bool:
        """True when the per-second and per-minute budgets allow one more
        call (and the daily budget, where the provider has one)."""
        self._roll_day(now)
        self._roll_second(now)
        self._roll_minute(now)
        if self.second_calls_used >= self._per_second_limit:
            return False
        if self.minute_calls_used >= self._per_minute_limit:
            return False
        daily = self._daily_limit
        if daily is not None and self.calls_used >= daily:
            return False
        if is_report and self.provider is Provider.QUICKBOOKS:
            self._roll_report_minute(now)
            if self.report_minute_calls_used >= QB_REPORT_CALLS_PER_MINUTE_UNVERIFIED:
                return False
        return True

    def seconds_until_second_reset(self, now: datetime) -> float:
        """How long to wait for the per-second window to roll over (0 when a
        call is allowed right now)."""
        self._roll_second(now)
        if self.second_calls_used < self._per_second_limit:
            return 0.0
        assert self.second_window_start is not None
        next_window = self.second_window_start + timedelta(seconds=1)
        return max((next_window - now).total_seconds(), 0.0)

    def seconds_until_minute_reset(self, now: datetime) -> float:
        self._roll_minute(now)
        if self.minute_calls_used < self._per_minute_limit:
            return 0.0
        assert self.minute_window_start is not None
        next_window = self.minute_window_start + timedelta(minutes=1)
        return max((next_window - now).total_seconds(), 0.0)

    def record_call(self, now: datetime, *, is_report: bool = False) -> None:
        """Records one completed call against every window."""
        self._roll_day(now)
        self._roll_second(now)
        self._roll_minute(now)
        self.second_calls_used += 1
        self.minute_calls_used += 1
        self.calls_used += 1
        if is_report:
            self._roll_report_minute(now)
            self.report_minute_calls_used += 1


def utcnow() -> datetime:
    return datetime.now(UTC)
