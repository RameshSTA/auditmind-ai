"""Shared cache with a TTL, behind one interface.

Two implementations: :class:`InMemoryCache` (one process, the default) and :class:`RedisCache`
(shared by every replica). Both store JSON-serialisable values only, so a value that works in
memory also works in Redis.

A cache is an optimisation, never a source of truth: the Redis cache treats every Redis failure
as a miss on read and a no-op on write, so a Redis outage makes the app slower, not broken.
``get_or_set`` is the usual entry point: it returns the cached value or computes and stores it.
Concurrent misses may each compute the value once (no stampede lock), which is fine for the
idempotent reads this is meant for.
"""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any, Protocol

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from auditmind_api.shared.settings import get_settings

logger = structlog.get_logger(__name__)


class Cache(Protocol):
    async def get(self, key: str) -> Any | None: ...

    async def set(self, key: str, value: Any, *, ttl_seconds: float) -> None: ...

    async def delete(self, key: str) -> None: ...


class InMemoryCache:
    """Per-process LRU with TTL. ``clock`` is injectable for tests."""

    def __init__(
        self, *, max_entries: int = 1024, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._max = max_entries
        self._clock = clock
        self._data: OrderedDict[str, tuple[float, str]] = OrderedDict()

    async def get(self, key: str) -> Any | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires_at, raw = entry
        if expires_at <= self._clock():
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return json.loads(raw)

    async def set(self, key: str, value: Any, *, ttl_seconds: float) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._data[key] = (self._clock() + ttl_seconds, json.dumps(value))
        self._data.move_to_end(key)
        while len(self._data) > self._max:
            self._data.popitem(last=False)

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)


class RedisCache:
    """Redis-backed cache. Keys are namespaced with ``prefix``."""

    def __init__(self, client: Redis, *, prefix: str = "am:cache:") -> None:
        self._client = client
        self._prefix = prefix

    async def get(self, key: str) -> Any | None:
        try:
            raw = await self._client.get(self._prefix + key)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("cache_redis_unavailable", op="get", error=type(exc).__name__)
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    async def set(self, key: str, value: Any, *, ttl_seconds: float) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        try:
            await self._client.set(
                self._prefix + key, json.dumps(value), px=max(1, int(ttl_seconds * 1000))
            )
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("cache_redis_unavailable", op="set", error=type(exc).__name__)

    async def delete(self, key: str) -> None:
        try:
            await self._client.delete(self._prefix + key)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("cache_redis_unavailable", op="delete", error=type(exc).__name__)


async def get_or_set(
    cache: Cache,
    key: str,
    compute: Callable[[], Awaitable[Any]],
    *,
    ttl_seconds: float,
) -> Any:
    """Returns the cached value, or computes it, stores it and returns it.

    ``None`` is not cacheable (it means "miss"); a ``compute`` that returns ``None`` is
    recomputed each call.
    """
    cached = await cache.get(key)
    if cached is not None:
        return cached
    value = await compute()
    if value is not None:
        await cache.set(key, value, ttl_seconds=ttl_seconds)
    return value


@lru_cache(maxsize=1)
def get_cache() -> Cache:
    settings = get_settings()
    if settings.cache_backend == "redis" and settings.redis_url:
        client = Redis.from_url(
            settings.redis_url,
            socket_timeout=0.25,
            socket_connect_timeout=0.25,
            decode_responses=True,
        )
        return RedisCache(client)
    return InMemoryCache()
