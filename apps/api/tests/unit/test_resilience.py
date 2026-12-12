"""Unit tests for shared/resilience.py. No real sleeping, no network: clock, sleep and rng are
injected."""

from __future__ import annotations

import pytest

from auditmind_api.shared.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    RetryPolicy,
    backoff_delay,
    retry_async,
)


class Boom(Exception):
    pass


class NotFound(Exception):
    pass


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Flaky:
    """Fails ``failures`` times, then succeeds."""

    def __init__(self, failures: int, exc: type[Exception] = Boom) -> None:
        self.failures = failures
        self.calls = 0
        self.exc = exc

    async def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.exc("nope")
        return "ok"


async def _no_sleep(_seconds: float) -> None:
    return None


# ------------------------------------------------------------------------------------ backoff


def test_backoff_ceiling_doubles_and_is_capped() -> None:
    policy = RetryPolicy(max_attempts=10, base_delay_seconds=1.0, max_delay_seconds=5.0)
    # rng() == 1.0 gives the ceiling itself.
    assert backoff_delay(1, policy, lambda: 1.0) == 1.0
    assert backoff_delay(2, policy, lambda: 1.0) == 2.0
    assert backoff_delay(3, policy, lambda: 1.0) == 4.0
    assert backoff_delay(4, policy, lambda: 1.0) == 5.0  # capped
    assert backoff_delay(9, policy, lambda: 1.0) == 5.0


def test_backoff_is_full_jitter() -> None:
    policy = RetryPolicy(base_delay_seconds=2.0, max_delay_seconds=10.0)
    assert backoff_delay(1, policy, lambda: 0.0) == 0.0
    assert backoff_delay(1, policy, lambda: 0.5) == 1.0


def test_policy_validation() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValueError):
        RetryPolicy(base_delay_seconds=5.0, max_delay_seconds=1.0)


# --------------------------------------------------------------------------------------- retry


async def test_retry_succeeds_after_transient_failures() -> None:
    op = Flaky(failures=2)
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)

    result = await retry_async(
        op, policy=RetryPolicy(max_attempts=3), retry_on=(Boom,), sleep=sleep, rng=lambda: 1.0
    )
    assert result == "ok"
    assert op.calls == 3
    assert sleeps == [0.2, 0.4]


async def test_retry_raises_last_error_when_exhausted() -> None:
    op = Flaky(failures=10)
    with pytest.raises(Boom):
        await retry_async(op, policy=RetryPolicy(max_attempts=3), retry_on=(Boom,), sleep=_no_sleep)
    assert op.calls == 3


async def test_retry_does_not_retry_unlisted_exceptions() -> None:
    op = Flaky(failures=10, exc=NotFound)
    with pytest.raises(NotFound):
        await retry_async(op, retry_on=(Boom,), sleep=_no_sleep)
    assert op.calls == 1


async def test_retry_never_retries_an_open_circuit() -> None:
    calls = 0

    async def op() -> None:
        nonlocal calls
        calls += 1
        raise CircuitOpenError("xero", retry_after_seconds=5)

    with pytest.raises(CircuitOpenError):
        await retry_async(op, retry_on=(Exception,), sleep=_no_sleep)
    assert calls == 1


async def test_retry_honours_server_delay_hint_capped_by_policy() -> None:
    op = Flaky(failures=2)
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)

    await retry_async(
        op,
        policy=RetryPolicy(max_attempts=3, base_delay_seconds=0.1, max_delay_seconds=4.0),
        retry_on=(Boom,),
        delay_hint=lambda _e: 30.0,
        sleep=sleep,
    )
    assert sleeps == [4.0, 4.0]


# ----------------------------------------------------------------------------------- breaker


async def _fail(breaker: CircuitBreaker, times: int) -> None:
    for _ in range(times):
        with pytest.raises(Boom):
            await breaker.call(Flaky(failures=1))


async def test_breaker_opens_after_threshold_and_rejects_without_calling() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker("dep", failure_threshold=3, recovery_timeout_seconds=30, clock=clock)
    await _fail(breaker, 3)
    assert breaker.state is CircuitState.OPEN

    op = Flaky(failures=0)
    with pytest.raises(CircuitOpenError) as info:
        await breaker.call(op)
    assert op.calls == 0
    assert info.value.status_code == 503
    assert info.value.retry_after_seconds == 30.0


async def test_success_resets_the_failure_count() -> None:
    breaker = CircuitBreaker("dep", failure_threshold=3, clock=FakeClock())
    await _fail(breaker, 2)
    assert await breaker.call(Flaky(failures=0)) == "ok"
    await _fail(breaker, 2)  # would be 4 in a row without the reset
    assert breaker.state is CircuitState.CLOSED


async def test_half_open_success_closes_the_circuit() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker("dep", failure_threshold=1, recovery_timeout_seconds=10, clock=clock)
    await _fail(breaker, 1)
    assert breaker.state is CircuitState.OPEN

    clock.advance(10)
    assert breaker.state is CircuitState.HALF_OPEN
    assert await breaker.call(Flaky(failures=0)) == "ok"
    assert breaker.state is CircuitState.CLOSED


async def test_half_open_failure_reopens_the_circuit() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker("dep", failure_threshold=1, recovery_timeout_seconds=10, clock=clock)
    await _fail(breaker, 1)
    clock.advance(10)
    await _fail(breaker, 1)  # the trial call fails
    assert breaker.state is CircuitState.OPEN
    with pytest.raises(CircuitOpenError):
        await breaker.call(Flaky(failures=0))


async def test_half_open_limits_concurrent_trial_calls() -> None:
    import asyncio

    clock = FakeClock()
    breaker = CircuitBreaker(
        "dep", failure_threshold=1, recovery_timeout_seconds=10, half_open_max_calls=1, clock=clock
    )
    await _fail(breaker, 1)
    clock.advance(10)

    gate = asyncio.Event()

    async def slow() -> str:
        await gate.wait()
        return "ok"

    trial = asyncio.create_task(breaker.call(slow))
    await asyncio.sleep(0)  # let the trial call start
    with pytest.raises(CircuitOpenError):
        await breaker.call(Flaky(failures=0))  # second concurrent call is refused
    gate.set()
    assert await trial == "ok"
    assert breaker.state is CircuitState.CLOSED


async def test_non_failure_exceptions_do_not_trip_the_breaker() -> None:
    breaker = CircuitBreaker(
        "dep",
        failure_threshold=2,
        is_failure=lambda e: not isinstance(e, NotFound),
        clock=FakeClock(),
    )
    for _ in range(5):
        with pytest.raises(NotFound):
            await breaker.call(Flaky(failures=1, exc=NotFound))
    assert breaker.state is CircuitState.CLOSED


async def test_retry_inside_breaker_counts_one_failure_per_logical_call() -> None:
    breaker = CircuitBreaker("dep", failure_threshold=2, clock=FakeClock())

    async def logical_call() -> str:
        return await retry_async(
            Flaky(failures=99),
            policy=RetryPolicy(max_attempts=3),
            retry_on=(Boom,),
            sleep=_no_sleep,
        )

    with pytest.raises(Boom):
        await breaker.call(logical_call)
    assert breaker.state is CircuitState.CLOSED  # one logical failure, threshold is 2
    with pytest.raises(Boom):
        await breaker.call(logical_call)
    assert breaker.state is CircuitState.OPEN
