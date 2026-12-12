"""Unit tests for shared/idempotency.py: the in-memory store and the ASGI middleware, driven
through httpx's ASGITransport against a tiny Starlette app. The Postgres store needs a database
and is covered by the integration suite."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from auditmind_api.shared.idempotency import (
    ClaimResult,
    IdempotencyMiddleware,
    InMemoryIdempotencyStore,
    StoredResponse,
    caller_scope,
    request_fingerprint,
)

KEY = "order-123"


class Harness:
    def __init__(self, *, max_body_bytes: int = 1024) -> None:
        self.calls = 0
        self.seen_bodies: list[bytes] = []
        self.status = 201
        self.gate: asyncio.Event | None = None
        self.store = InMemoryIdempotencyStore()
        self.max_body_bytes = max_body_bytes

    async def endpoint(self, request: Request) -> JSONResponse:
        self.calls += 1
        self.seen_bodies.append(await request.body())
        if self.gate is not None:
            await self.gate.wait()
        return JSONResponse({"call": self.calls}, status_code=self.status)

    def client(self) -> httpx.AsyncClient:
        app = Starlette(
            routes=[
                Route("/things", self.endpoint, methods=["POST", "GET"]),
                Route("/other", self.endpoint, methods=["POST"]),
            ]
        )
        app.add_middleware(
            IdempotencyMiddleware,
            store_provider=lambda: self.store,
            max_body_bytes=self.max_body_bytes,
        )
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _headers(key: str = KEY, token: str = "Bearer alice") -> dict[str, str]:
    return {"Idempotency-Key": key, "Authorization": token}


async def test_without_a_key_every_request_runs() -> None:
    h = Harness()
    async with h.client() as c:
        await c.post("/things", json={"a": 1})
        await c.post("/things", json={"a": 1})
    assert h.calls == 2


async def test_same_key_same_request_replays_the_first_response() -> None:
    h = Harness()
    async with h.client() as c:
        first = await c.post("/things", json={"a": 1}, headers=_headers())
        second = await c.post("/things", json={"a": 1}, headers=_headers())
    assert h.calls == 1
    assert first.status_code == second.status_code == 201
    assert second.json() == first.json() == {"call": 1}
    assert second.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in first.headers


async def test_same_key_different_body_is_rejected() -> None:
    h = Harness()
    async with h.client() as c:
        await c.post("/things", json={"a": 1}, headers=_headers())
        reused = await c.post("/things", json={"a": 2}, headers=_headers())
        other_path = await c.post("/other", json={"a": 1}, headers=_headers())
    assert reused.status_code == 422
    assert reused.headers["content-type"].startswith("application/problem+json")
    assert reused.json()["type"].endswith("/idempotency-key-reuse")
    assert other_path.status_code == 422
    assert h.calls == 1


async def test_handler_receives_the_body_unchanged() -> None:
    h = Harness()
    async with h.client() as c:
        await c.post("/things", content=b"hello world", headers=_headers())
    assert h.seen_bodies == [b"hello world"]


async def test_concurrent_duplicate_gets_409_while_first_is_running() -> None:
    h = Harness()
    h.gate = asyncio.Event()
    async with h.client() as c:
        first = asyncio.create_task(c.post("/things", json={"a": 1}, headers=_headers()))
        while h.calls == 0:
            await asyncio.sleep(0)
        duplicate = await c.post("/things", json={"a": 1}, headers=_headers())
        h.gate.set()
        done = await first
    assert duplicate.status_code == 409
    assert duplicate.headers["retry-after"] == "1"
    assert done.status_code == 201
    assert h.calls == 1


async def test_server_errors_are_not_stored_so_the_retry_runs_again() -> None:
    h = Harness()
    h.status = 503
    async with h.client() as c:
        failed = await c.post("/things", json={"a": 1}, headers=_headers())
        h.status = 201
        retried = await c.post("/things", json={"a": 1}, headers=_headers())
    assert failed.status_code == 503
    assert retried.status_code == 201
    assert h.calls == 2


async def test_client_errors_are_stored_and_replayed() -> None:
    h = Harness()
    h.status = 400
    async with h.client() as c:
        await c.post("/things", json={"a": 1}, headers=_headers())
        again = await c.post("/things", json={"a": 1}, headers=_headers())
    assert again.status_code == 400
    assert again.headers["idempotent-replayed"] == "true"
    assert h.calls == 1


async def test_keys_are_scoped_per_caller() -> None:
    h = Harness()
    async with h.client() as c:
        a = await c.post("/things", json={}, headers=_headers(token="Bearer alice"))
        b = await c.post("/things", json={}, headers=_headers(token="Bearer bob"))
    assert (a.json(), b.json()) == ({"call": 1}, {"call": 2})


@pytest.mark.parametrize("bad_key", ["has space", "x" * 256, "tab\there", "naïve"])
async def test_invalid_key_is_a_400(bad_key: str) -> None:
    h = Harness()
    async with h.client() as c:
        try:
            response = await c.post("/things", json={}, headers=_headers(key=bad_key))
        except UnicodeEncodeError:  # httpx refuses to send non-ASCII header values itself
            return
    assert response.status_code == 400
    assert h.calls == 0


async def test_get_requests_ignore_the_key() -> None:
    h = Harness()
    async with h.client() as c:
        await c.get("/things", headers=_headers())
        await c.get("/things", headers=_headers())
    assert h.calls == 2


async def test_large_bodies_skip_idempotency_but_reach_the_handler_intact() -> None:
    h = Harness(max_body_bytes=16)
    payload = b"x" * 100
    async with h.client() as c:
        await c.post("/things", content=payload, headers=_headers())
        await c.post("/things", content=payload, headers=_headers())
    assert h.calls == 2
    assert h.seen_bodies == [payload, payload]


# ---------------------------------------------------------------------------- store + helpers


def test_fingerprint_cannot_be_forged_by_moving_bytes_between_fields() -> None:
    a = request_fingerprint("POST", "/a", b"b", b"c")
    b = request_fingerprint("POST", "/a", b"", b"bc")
    c = request_fingerprint("POST", "/ab", b"", b"c")
    assert len({a, b, c}) == 3


def test_caller_scope_never_contains_the_credential() -> None:
    scope = caller_scope("Bearer super-secret")
    assert "super-secret" not in scope
    assert scope == caller_scope("Bearer super-secret")
    assert scope != caller_scope(None)


async def test_store_entries_expire() -> None:
    now = [0.0]
    clock: Callable[[], float] = lambda: now[0]  # noqa: E731
    store = InMemoryIdempotencyStore(ttl_seconds=100, clock=clock)
    response = StoredResponse(200, (), b"{}")

    assert (await store.claim("s", "k", "fp")).result is ClaimResult.CLAIMED
    await store.complete("s", "k", response)
    assert (await store.claim("s", "k", "fp")).result is ClaimResult.REPLAY
    now[0] = 101.0
    assert (await store.claim("s", "k", "fp")).result is ClaimResult.CLAIMED


async def test_stale_in_flight_claim_is_reclaimed() -> None:
    now = [0.0]
    store = InMemoryIdempotencyStore(in_flight_timeout_seconds=30, clock=lambda: now[0])
    assert (await store.claim("s", "k", "fp")).result is ClaimResult.CLAIMED
    assert (await store.claim("s", "k", "fp")).result is ClaimResult.IN_FLIGHT
    now[0] = 31.0  # the owner died without completing or releasing
    assert (await store.claim("s", "k", "fp")).result is ClaimResult.CLAIMED


async def test_store_evicts_oldest_beyond_max_entries() -> None:
    store = InMemoryIdempotencyStore(max_entries=2)
    for key in ("a", "b", "c"):
        await store.claim("s", key, "fp")
    assert (await store.claim("s", "a", "fp")).result is ClaimResult.CLAIMED  # was evicted
