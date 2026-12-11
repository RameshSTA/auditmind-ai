"""In-memory fixed-window rate limiting.

One process-wide limiter per service, keyed by caller-controlled strings
(user id, engagement id, client IP). Deliberately in-memory and
single-process: this deployment runs one API replica behind the BFF, so a
shared counter would be a second datastore for no benefit; a multi-replica
deployment must switch to the shared store (``AUDITMIND_RATE_LIMIT_BACKEND=redis``,
:class:`RedisRateLimiter` below) behind the same interface — the interface is the contract, the
dict is the implementation. If Redis is unreachable the Redis limiter degrades to the in-memory
one (per-replica limits) instead of failing requests.

Semantics: sliding window of 60 seconds per key (timestamps pruned on every
check, so a burst at the window edge cannot double-spend the budget the way
a naive fixed window can). ``allow`` is the only mutating call; ``retry_after``
reports how long until the oldest entry in the window expires, which is what
the 429's ``Retry-After`` header carries. A limiter with ``enabled=False``
allows everything (tests and local dev can switch it off via settings).

Threading: ``asyncio.Lock`` guards the dict — this is async code, not threads,
so a lock (not a mutex) is the right primitive; the critical section is a
few dict operations, never I/O.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from typing import Protocol

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from auditmind_api.shared.settings import get_settings

logger = structlog.get_logger(__name__)


class RateLimiter:
    """Sliding-window rate limiter over string keys."""

    def __init__(self, *, window_seconds: int = 60, enabled: bool = True) -> None:
        self._window_seconds = window_seconds
        self._enabled = enabled
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def allow(self, key: str, *, limit: int) -> bool:
        """Records one hit for ``key``; ``True`` if still within ``limit``."""
        if not self._enabled:
            return True
        now = time.monotonic()
        async with self._lock:
            hits = self._hits.setdefault(key, deque())
            cutoff = now - self._window_seconds
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True

    async def retry_after_seconds(self, key: str) -> float:
        """Seconds until the oldest hit for ``key`` leaves the window (0 if none)."""
        now = time.monotonic()
        async with self._lock:
            hits = self._hits.get(key)
            if not hits:
                return 0.0
            return max(0.0, hits[0] + self._window_seconds - now)

    async def reset(self) -> None:
        """Clears all counters — tests only, never called in production code."""
        async with self._lock:
            self._hits.clear()


class Limiter(Protocol):
    """What the middleware and the identity dependencies need from a limiter."""

    async def allow(self, key: str, *, limit: int) -> bool: ...

    async def retry_after_seconds(self, key: str) -> float: ...

    async def reset(self) -> None: ...


# Atomic sliding window on one sorted set per key. Uses the Redis server's own clock (TIME), so
# replicas with skewed clocks still agree on the window. Returns 1 if the hit was recorded and 0
# if the key is already at ``limit``.
_ALLOW_LUA = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if redis.call('ZCARD', KEYS[1]) >= limit then
  return 0
end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
return 1
"""

_LOG_THROTTLE_SECONDS = 30.0


class RedisRateLimiter:
    """Sliding-window limiter shared by every replica, backed by Redis.

    Same semantics as :class:`RateLimiter`. Redis failures never fail a request: the call is
    served by ``fallback`` (an in-memory limiter), so a Redis outage weakens limits to
    per-replica instead of taking the API down. Keep the client's socket timeouts short so an
    unreachable Redis costs a few hundred milliseconds, not a hung request.
    """

    def __init__(
        self,
        client: Redis,
        *,
        fallback: RateLimiter,
        window_seconds: int = 60,
        enabled: bool = True,
        key_prefix: str = "auditmind:rl:",
    ) -> None:
        self._client = client
        self._fallback = fallback
        self._window_seconds = window_seconds
        self._enabled = enabled
        self._prefix = key_prefix
        self._script = client.register_script(_ALLOW_LUA)
        self._last_logged = float("-inf")

    def _log_failure(self, exc: BaseException) -> None:
        now = time.monotonic()
        if now - self._last_logged >= _LOG_THROTTLE_SECONDS:
            self._last_logged = now
            logger.warning("rate_limit_redis_unavailable", error=type(exc).__name__)

    async def allow(self, key: str, *, limit: int) -> bool:
        if not self._enabled:
            return True
        try:
            allowed = await self._script(
                keys=[self._prefix + key],
                args=[self._window_seconds, limit, uuid.uuid4().hex],
            )
        except (RedisError, OSError, TimeoutError) as exc:
            self._log_failure(exc)
            return await self._fallback.allow(key, limit=limit)
        return bool(int(allowed))

    async def retry_after_seconds(self, key: str) -> float:
        try:
            oldest = await self._client.zrange(self._prefix + key, 0, 0, withscores=True)
            if not oldest:
                return 0.0
            seconds, microseconds = await self._client.time()
        except (RedisError, OSError, TimeoutError) as exc:
            self._log_failure(exc)
            return await self._fallback.retry_after_seconds(key)
        now = float(seconds) + float(microseconds) / 1_000_000
        return max(0.0, float(oldest[0][1]) + self._window_seconds - now)

    async def reset(self) -> None:
        """Deletes every counter under this prefix — tests only."""
        try:
            async for redis_key in self._client.scan_iter(match=self._prefix + "*"):
                await self._client.delete(redis_key)
        except (RedisError, OSError, TimeoutError) as exc:
            self._log_failure(exc)
        await self._fallback.reset()


class ConfiguredLimiter:
    """The process-wide limiter. Picks its backend from settings on first use, so importing this
    module never reads settings or opens a connection, and call sites keep using
    ``default_limiter.allow(...)`` unchanged."""

    def __init__(self) -> None:
        self._delegate: Limiter | None = None

    def _resolve(self) -> Limiter:
        if self._delegate is None:
            memory = RateLimiter()
            try:
                settings = get_settings()
            except Exception:  # noqa: BLE001 - settings problems surface at startup, not here
                self._delegate = memory
                return self._delegate
            if settings.rate_limit_backend == "redis" and settings.redis_url:
                client = Redis.from_url(
                    settings.redis_url, socket_timeout=0.25, socket_connect_timeout=0.25
                )
                self._delegate = RedisRateLimiter(client, fallback=memory)
                logger.info("rate_limit_backend", backend="redis")
            else:
                self._delegate = memory
        return self._delegate

    async def allow(self, key: str, *, limit: int) -> bool:
        return await self._resolve().allow(key, limit=limit)

    async def retry_after_seconds(self, key: str) -> float:
        return await self._resolve().retry_after_seconds(key)

    async def reset(self) -> None:
        await self._resolve().reset()


# Process-wide default: one limiter per service process, shared by the
# middleware (IP bucket) and the identity dependencies (user/engagement
# buckets) so a caller cannot evade one bucket by switching endpoints.
default_limiter = ConfiguredLimiter()
