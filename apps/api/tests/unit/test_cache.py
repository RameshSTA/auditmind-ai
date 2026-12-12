"""Shared cache: TTL, LRU eviction, JSON-only values, Redis failure = miss."""

from __future__ import annotations

import fakeredis.aioredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from auditmind_api.shared.cache import InMemoryCache, RedisCache, get_or_set


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_memory_set_get_and_expiry() -> None:
    clock = _Clock()
    cache = InMemoryCache(clock=clock)
    await cache.set("k", {"a": [1, 2]}, ttl_seconds=10)
    assert await cache.get("k") == {"a": [1, 2]}
    clock.now += 10
    assert await cache.get("k") is None


async def test_memory_evicts_least_recently_used() -> None:
    cache = InMemoryCache(max_entries=2)
    await cache.set("a", 1, ttl_seconds=60)
    await cache.set("b", 2, ttl_seconds=60)
    assert await cache.get("a") == 1  # touch a, so b is now the oldest
    await cache.set("c", 3, ttl_seconds=60)
    assert await cache.get("b") is None
    assert await cache.get("a") == 1
    assert await cache.get("c") == 3


async def test_memory_delete_and_bad_ttl() -> None:
    cache = InMemoryCache()
    await cache.set("k", 1, ttl_seconds=5)
    await cache.delete("k")
    assert await cache.get("k") is None
    with pytest.raises(ValueError):
        await cache.set("k", 1, ttl_seconds=0)


async def test_get_or_set_computes_once() -> None:
    cache = InMemoryCache()
    calls = 0

    async def compute() -> dict[str, int]:
        nonlocal calls
        calls += 1
        return {"n": calls}

    first = await get_or_set(cache, "k", compute, ttl_seconds=30)
    second = await get_or_set(cache, "k", compute, ttl_seconds=30)
    assert first == second == {"n": 1}
    assert calls == 1


async def test_get_or_set_does_not_cache_none() -> None:
    cache = InMemoryCache()
    calls = 0

    async def compute() -> None:
        nonlocal calls
        calls += 1

    await get_or_set(cache, "k", compute, ttl_seconds=30)
    await get_or_set(cache, "k", compute, ttl_seconds=30)
    assert calls == 2


async def test_redis_roundtrip_ttl_and_prefix() -> None:
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    cache = RedisCache(client, prefix="t:")
    await cache.set("k", {"x": 1}, ttl_seconds=30)
    assert await cache.get("k") == {"x": 1}
    assert await client.get("t:k") is not None
    assert 0 < await client.pttl("t:k") <= 30_000
    await cache.delete("k")
    assert await cache.get("k") is None


async def test_redis_failure_is_a_miss_not_an_error() -> None:
    class Broken:
        async def get(self, *a: object, **k: object) -> None:
            raise RedisConnectionError("down")

        async def set(self, *a: object, **k: object) -> None:
            raise RedisConnectionError("down")

        async def delete(self, *a: object, **k: object) -> None:
            raise RedisConnectionError("down")

    cache = RedisCache(Broken())  # type: ignore[arg-type]
    await cache.set("k", 1, ttl_seconds=5)
    assert await cache.get("k") is None
    await cache.delete("k")
    assert await get_or_set(cache, "k", _const, ttl_seconds=5) == 7


async def _const() -> int:
    return 7
