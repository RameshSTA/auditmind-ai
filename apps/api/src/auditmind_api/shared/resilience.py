"""Resilience primitives for calls to things we do not control (LLM, Xero, MYOB, Neo4j, ...).

Two small, dependency-free building blocks, both unit-testable without a network:

* :func:`retry_async` — bounded retries with exponential backoff and **full jitter**. Full jitter
  (a random delay between 0 and the exponential ceiling) is used on purpose: with plain
  exponential backoff every client that failed together retries together, which is exactly the
  thundering herd that keeps a recovering dependency down.
* :class:`CircuitBreaker` — stops calling a dependency that is failing, so one slow or dead
  upstream cannot tie up every worker and take the whole API down with it. States:

  ``CLOSED``     normal; consecutive failures are counted.
  ``OPEN``       calls fail immediately with :class:`CircuitOpenError` (HTTP 503 + Retry-After)
                 until ``recovery_timeout_seconds`` has passed.
  ``HALF_OPEN``  a limited number of trial calls are let through. One success closes the circuit,
                 one failure re-opens it.

Standard usage (see ``docs/engineering/SYSTEM_DESIGN_STANDARDS.md``): retry *inside* the breaker
so a burst of retried failures counts once per logical call, and never retry a call that is not
idempotent unless it carries an idempotency key::

    xero_breaker = CircuitBreaker("xero", is_failure=lambda e: not isinstance(e, XeroNotFound))

    async def fetch() -> Page:
        return await retry_async(
            lambda: client.get_page(...),
            policy=RetryPolicy(max_attempts=3),
            retry_on=(httpx.TransportError, XeroApiError),
        )

    page = await xero_breaker.call(fetch)

The clock, sleep and random source are injectable so tests never sleep for real.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

import structlog
from fastapi import status

from auditmind_api.shared.errors import AuditMindError

logger = structlog.get_logger(__name__)

T = TypeVar("T")


class CircuitOpenError(AuditMindError):
    """503 — the dependency's circuit is open, so the call was not attempted."""

    type_slug = "dependency-unavailable"
    title = "Dependency temporarily unavailable"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    def __init__(self, dependency: str, *, retry_after_seconds: float) -> None:
        super().__init__(
            f"{dependency} is temporarily unavailable. Retry after "
            f"{max(1, int(retry_after_seconds))} seconds."
        )
        self.dependency = dependency
        self.retry_after_seconds = max(1.0, retry_after_seconds)


# --------------------------------------------------------------------------------------- retry


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How many times to try and how long to wait between tries."""

    max_attempts: int = 3
    base_delay_seconds: float = 0.2
    max_delay_seconds: float = 5.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.base_delay_seconds < 0 or self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError("delays must satisfy 0 <= base_delay <= max_delay")


def backoff_delay(
    attempt: int, policy: RetryPolicy, rng: Callable[[], float] = random.random
) -> float:
    """Full-jitter delay before retry number ``attempt`` (1 = the first retry).

    ``rng`` returns a float in ``[0, 1)``. The ceiling doubles each attempt and is capped at
    ``policy.max_delay_seconds``.
    """
    ceiling = min(policy.max_delay_seconds, policy.base_delay_seconds * float(2 ** (attempt - 1)))
    return ceiling * rng()


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy = RetryPolicy(),  # noqa: B008 — frozen dataclass, safe as a default
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    delay_hint: Callable[[BaseException], float | None] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: Callable[[], float] = random.random,
) -> T:
    """Runs ``operation`` up to ``policy.max_attempts`` times.

    Only exceptions in ``retry_on`` are retried; anything else propagates immediately, as does
    :class:`CircuitOpenError` (retrying into an open circuit defeats it). ``delay_hint`` lets the
    caller honour a server-provided wait (for example a 429 ``Retry-After``): when it returns a
    number, that value (capped at ``max_delay_seconds``) replaces the computed backoff.
    The last exception is re-raised unchanged once attempts are exhausted.
    """
    attempt = 1
    while True:
        try:
            return await operation()
        except CircuitOpenError:
            raise
        except retry_on as exc:
            if attempt >= policy.max_attempts:
                logger.warning("retry_exhausted", attempts=attempt, error=type(exc).__name__)
                raise
            hinted = delay_hint(exc) if delay_hint else None
            delay = (
                min(policy.max_delay_seconds, max(0.0, hinted))
                if hinted is not None
                else backoff_delay(attempt, policy, rng)
            )
            logger.info(
                "retrying",
                attempt=attempt,
                next_delay_seconds=round(delay, 3),
                error=type(exc).__name__,
            )
            await sleep(delay)
            attempt += 1


# --------------------------------------------------------------------------- circuit breaker


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Per-dependency circuit breaker. One instance per dependency, shared by all callers.

    State is per process. With several replicas each opens independently, which is the intended
    behaviour: a breaker protects *this* process's workers, and needs no shared store.
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        half_open_max_calls: int = 1,
        is_failure: Callable[[BaseException], bool] = lambda _exc: True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1 or half_open_max_calls < 1 or recovery_timeout_seconds <= 0:
            raise ValueError("thresholds and timeout must be positive")
        self.name = name
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout_seconds
        self._half_open_max_calls = half_open_max_calls
        self._is_failure = is_failure
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at = 0.0
        self._half_open_in_flight = 0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        """Current state; reports HALF_OPEN once the recovery timeout has elapsed."""
        if (
            self._state is CircuitState.OPEN
            and self._clock() - self._opened_at >= self._recovery_timeout
        ):
            return CircuitState.HALF_OPEN
        return self._state

    async def call(self, operation: Callable[[], Awaitable[T]]) -> T:
        """Runs ``operation`` through the breaker.

        Raises :class:`CircuitOpenError` without calling ``operation`` while the circuit is open.
        An exception that ``is_failure`` rejects (for example a 404 from the dependency) is
        re-raised but counted as a success: the dependency answered.
        """
        await self._before_call()
        try:
            result = await operation()
        except BaseException as exc:
            if isinstance(exc, Exception) and self._is_failure(exc):
                await self._on_failure()
            else:
                await self._on_success()
            raise
        await self._on_success()
        return result

    async def _before_call(self) -> None:
        async with self._lock:
            if self._state is CircuitState.OPEN:
                elapsed = self._clock() - self._opened_at
                if elapsed < self._recovery_timeout:
                    raise CircuitOpenError(
                        self.name, retry_after_seconds=self._recovery_timeout - elapsed
                    )
                self._transition(CircuitState.HALF_OPEN)
            if self._state is CircuitState.HALF_OPEN:
                if self._half_open_in_flight >= self._half_open_max_calls:
                    raise CircuitOpenError(self.name, retry_after_seconds=1.0)
                self._half_open_in_flight += 1

    async def _on_success(self) -> None:
        async with self._lock:
            if self._state is CircuitState.HALF_OPEN:
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
                self._transition(CircuitState.CLOSED)
            self._consecutive_failures = 0

    async def _on_failure(self) -> None:
        async with self._lock:
            if self._state is CircuitState.HALF_OPEN:
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
                self._transition(CircuitState.OPEN)
                return
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._failure_threshold:
                self._transition(CircuitState.OPEN)

    def _transition(self, new_state: CircuitState) -> None:
        old = self._state
        self._state = new_state
        if new_state is CircuitState.OPEN:
            self._opened_at = self._clock()
            self._half_open_in_flight = 0
        if new_state is CircuitState.CLOSED:
            self._consecutive_failures = 0
            self._half_open_in_flight = 0
        logger.warning("circuit_state_change", dependency=self.name, old=old, new=new_state)
