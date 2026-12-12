"""The graph store retries Neo4j outages and opens a breaker when Neo4j stays down."""

from __future__ import annotations

from typing import Any

import pytest
from neo4j.exceptions import ClientError, ServiceUnavailable

from auditmind_api.kg.infrastructure.neo4j_graph_store import Neo4jGraphStore
from auditmind_api.shared.resilience import CircuitBreaker, CircuitOpenError, CircuitState


class _Result:
    async def data(self) -> list[dict[str, Any]]:
        return []

    def __aiter__(self) -> Any:
        async def gen() -> Any:
            return
            yield

        return gen()


class _Session:
    def __init__(self, behaviour: list[BaseException | None]) -> None:
        self.behaviour = behaviour
        self.calls = 0

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_a: object) -> None:
        return None

    async def run(self, *_a: Any, **_k: Any) -> _Result:
        self.calls += 1
        outcome = self.behaviour.pop(0) if self.behaviour else None
        if outcome is not None:
            raise outcome
        return _Result()


class _Driver:
    def __init__(self, session: _Session) -> None:
        self._session = session

    def session(self) -> _Session:
        return self._session


def _store(session: _Session) -> tuple[Neo4jGraphStore, CircuitBreaker]:
    breaker = CircuitBreaker(
        "neo4j-test",
        failure_threshold=3,
        recovery_timeout_seconds=30.0,
        is_failure=lambda exc: isinstance(exc, ServiceUnavailable),
    )
    return Neo4jGraphStore(_Driver(session), breaker=breaker), breaker  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_s: float) -> None:
        return None

    monkeypatch.setattr("auditmind_api.shared.resilience.asyncio.sleep", instant)


async def test_a_transient_outage_is_retried_then_succeeds() -> None:
    session = _Session([ServiceUnavailable("down"), ServiceUnavailable("down"), None])
    store, _ = _store(session)
    await store.list_vendors(engagement_id="e1")
    assert session.calls == 3


async def test_a_bad_query_is_not_retried() -> None:
    session = _Session([ClientError("syntax error")])
    store, _ = _store(session)
    with pytest.raises(ClientError):
        await store.list_vendors(engagement_id="e1")
    assert session.calls == 1


async def test_a_persistent_outage_opens_the_breaker_and_then_fails_fast() -> None:
    session = _Session([ServiceUnavailable("down")] * 10)
    store, breaker = _store(session)
    with pytest.raises(ServiceUnavailable):
        await store.list_vendors(engagement_id="e1")  # 3 attempts = threshold
    assert breaker.state == CircuitState.OPEN
    calls = session.calls
    with pytest.raises(CircuitOpenError):
        await store.list_vendors(engagement_id="e1")
    assert session.calls == calls
