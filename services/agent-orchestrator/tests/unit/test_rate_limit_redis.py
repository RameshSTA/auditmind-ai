"""Tests for RedisRateLimiter and ConfiguredLimiter. fakeredis executes the real Lua script, so
these cover the sliding-window logic itself, not a mock of it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fakeredis import FakeAsyncRedis, FakeServer

from agent_orchestrator.shared import rate_limit
from agent_orchestrator.shared.rate_limit import (
    ConfiguredLimiter,
    RateLimiter,
    RedisRateLimiter,
)


def _limiter(
    server: FakeServer, *, window_seconds: int = 60, enabled: bool = True
) -> RedisRateLimiter:
    client = FakeAsyncRedis(server=server)
    return RedisRateLimiter(
        client, fallback=RateLimiter(), window_seconds=window_seconds, enabled=enabled
    )


async def test_allows_up_to_the_limit_then_denies() -> None:
    limiter = _limiter(FakeServer())
    results = [await limiter.allow("user:1", limit=3) for _ in range(5)]
    assert results == [True, True, True, False, False]


async def test_keys_are_independent() -> None:
    limiter = _limiter(FakeServer())
    assert await limiter.allow("a", limit=1) is True
    assert await limiter.allow("a", limit=1) is False
    assert await limiter.allow("b", limit=1) is True


async def test_two_replicas_share_one_budget() -> None:
    """The point of the Redis backend: two limiter instances (two replicas) on one server."""
    server = FakeServer()
    replica_a, replica_b = _limiter(server), _limiter(server)
    assert await replica_a.allow("ip:9.9.9.9", limit=2) is True
    assert await replica_b.allow("ip:9.9.9.9", limit=2) is True
    assert await replica_a.allow("ip:9.9.9.9", limit=2) is False
    assert await replica_b.allow("ip:9.9.9.9", limit=2) is False


async def test_window_slides_so_old_hits_stop_counting() -> None:
    limiter = _limiter(FakeServer(), window_seconds=1)
    assert await limiter.allow("k", limit=1) is True
    assert await limiter.allow("k", limit=1) is False
    await asyncio.sleep(1.1)
    assert await limiter.allow("k", limit=1) is True


async def test_retry_after_reports_time_until_the_oldest_hit_expires() -> None:
    limiter = _limiter(FakeServer(), window_seconds=60)
    assert await limiter.retry_after_seconds("unknown") == 0.0
    await limiter.allow("k", limit=1)
    assert await limiter.allow("k", limit=1) is False
    retry_after = await limiter.retry_after_seconds("k")
    assert 55.0 < retry_after <= 60.0


async def test_disabled_limiter_allows_everything() -> None:
    limiter = _limiter(FakeServer(), enabled=False)
    assert all([await limiter.allow("k", limit=1) for _ in range(5)])


async def test_reset_clears_counters() -> None:
    limiter = _limiter(FakeServer())
    await limiter.allow("k", limit=1)
    assert await limiter.allow("k", limit=1) is False
    await limiter.reset()
    assert await limiter.allow("k", limit=1) is True


async def test_redis_outage_falls_back_to_memory_instead_of_failing() -> None:
    server = FakeServer()
    limiter = _limiter(server)
    server.connected = False  # every Redis command now raises ConnectionError
    results = [await limiter.allow("k", limit=2) for _ in range(3)]
    assert results == [True, True, False]  # the in-memory fallback still enforces the limit
    assert await limiter.retry_after_seconds("k") > 0.0


async def test_limiter_recovers_when_redis_comes_back() -> None:
    server = FakeServer()
    limiter = _limiter(server)
    server.connected = False
    assert await limiter.allow("k", limit=1) is True  # served by the fallback
    server.connected = True
    assert await limiter.allow("fresh", limit=1) is True  # Redis again
    assert await limiter.allow("fresh", limit=1) is False


# ------------------------------------------------------------------------ ConfiguredLimiter


def _settings(**values: Any) -> SimpleNamespace:
    return SimpleNamespace(**{"rate_limit_backend": "memory", "redis_url": "", **values})


async def test_default_backend_is_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "get_settings", lambda: _settings())
    limiter = ConfiguredLimiter()
    assert await limiter.allow("k", limit=1) is True
    assert await limiter.allow("k", limit=1) is False
    assert isinstance(limiter._delegate, RateLimiter)


async def test_redis_backend_is_selected_by_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rate_limit,
        "get_settings",
        lambda: _settings(rate_limit_backend="redis", redis_url="redis://localhost:6379/0"),
    )
    limiter = ConfiguredLimiter()
    assert isinstance(limiter._resolve(), RedisRateLimiter)


async def test_redis_backend_without_a_url_stays_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        rate_limit, "get_settings", lambda: _settings(rate_limit_backend="redis", redis_url="")
    )
    assert isinstance(ConfiguredLimiter()._resolve(), RateLimiter)


async def test_unreadable_settings_fall_back_to_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise RuntimeError("settings not available")

    monkeypatch.setattr(rate_limit, "get_settings", broken)
    limiter = ConfiguredLimiter()
    assert await limiter.allow("k", limit=1) is True
    assert isinstance(limiter._delegate, RateLimiter)


async def test_redis_url_pointing_nowhere_still_serves_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Misconfigured or unreachable Redis must degrade, never raise into a request."""
    monkeypatch.setattr(
        rate_limit,
        "get_settings",
        lambda: _settings(rate_limit_backend="redis", redis_url="redis://127.0.0.1:1/0"),
    )
    limiter = ConfiguredLimiter()
    assert await limiter.allow("k", limit=1) is True
    assert await limiter.allow("k", limit=1) is False
