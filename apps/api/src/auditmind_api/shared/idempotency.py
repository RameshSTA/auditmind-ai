"""Idempotency keys for mutating requests (POST / PUT / PATCH / DELETE).

A client that retries after a timeout must not create two investigations, two reports, or two
sync jobs. The client sends an ``Idempotency-Key`` header; the first request with a given key runs
normally and its response is stored, and any retry with the same key gets that stored response
back (with ``Idempotent-Replayed: true``) instead of running the handler again.

Rules, following the IETF ``Idempotency-Key`` header draft:

* Same key, same request  -> the stored response is replayed.
* Same key, still running -> 409 ``idempotency-key-in-use`` (the client retries shortly).
* Same key, different request (method, path, query or body differ) -> 422
  ``idempotency-key-reuse``. A key identifies one request, never "any request".
* Only responses below 500 are stored. A 5xx (or a crash) releases the key so the retry can run.
* Keys are scoped to the caller (a hash of the ``Authorization`` header), so two users picking the
  same key never see each other's responses.
* Bodies over ``max_body_bytes`` skip idempotency (uploads already deduplicate by content hash).
  Responses over the same limit are not stored.

Two stores sit behind the :class:`IdempotencyStore` port. :class:`InMemoryIdempotencyStore` is
per process, so it only holds with one replica; :class:`PostgresIdempotencyStore` is shared by all
replicas and is the one to use in production (``AUDITMIND_IDEMPOTENCY_BACKEND=postgres``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from auditmind_api.shared.database import get_session_factory
from auditmind_api.shared.settings import get_settings

logger = structlog.get_logger(__name__)

IDEMPOTENCY_HEADER = "idempotency-key"
REPLAY_HEADER = "idempotent-replayed"
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_KEY_PATTERN = re.compile(r"^[\x21-\x7e]{1,255}$")  # printable ASCII, no spaces
_PROBLEM_BASE_URI = "https://auditmind.ai/errors"
# Never stored or replayed: per-response values, and cookies.
_SKIPPED_RESPONSE_HEADERS = frozenset({"date", "server", "set-cookie", "x-trace-id"})


@dataclass(frozen=True, slots=True)
class StoredResponse:
    status_code: int
    headers: tuple[tuple[str, str], ...]
    body: bytes


class ClaimResult(StrEnum):
    CLAIMED = "claimed"  # first time seen: caller must run the handler, then complete/release
    REPLAY = "replay"  # finished earlier: replay ``Claim.response``
    IN_FLIGHT = "in_flight"  # another request with this key is still running
    MISMATCH = "mismatch"  # the key was used for a different request


@dataclass(frozen=True, slots=True)
class Claim:
    result: ClaimResult
    response: StoredResponse | None = None


class IdempotencyStore(Protocol):
    async def claim(self, scope: str, key: str, fingerprint: str) -> Claim: ...

    async def complete(self, scope: str, key: str, response: StoredResponse) -> None: ...

    async def release(self, scope: str, key: str) -> None: ...


def request_fingerprint(method: str, path: str, query: bytes, body: bytes) -> str:
    """Hash identifying "this exact request". Length-prefixed so field boundaries cannot be
    forged by moving bytes between the path, query and body."""
    digest = hashlib.sha256()
    for part in (method.encode(), path.encode(), query, body):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest()


def caller_scope(authorization: str | None) -> str:
    """Scope for a key: a hash of the credential, so the raw token is never stored."""
    return hashlib.sha256((authorization or "anonymous").encode()).hexdigest()


# ----------------------------------------------------------------------------- memory store


@dataclass(slots=True)
class _Entry:
    fingerprint: str
    created_at: float
    response: StoredResponse | None = None  # None while in flight


class InMemoryIdempotencyStore:
    """Per-process store. Correct for one replica, tests and local dev only."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 86_400.0,
        in_flight_timeout_seconds: float = 120.0,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._in_flight_timeout = in_flight_timeout_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
        self._lock = asyncio.Lock()

    def _is_stale(self, entry: _Entry) -> bool:
        age = self._clock() - entry.created_at
        if entry.response is None:
            return age > self._in_flight_timeout
        return age > self._ttl

    async def claim(self, scope: str, key: str, fingerprint: str) -> Claim:
        async with self._lock:
            slot = (scope, key)
            entry = self._entries.get(slot)
            if entry is not None and self._is_stale(entry):
                del self._entries[slot]
                entry = None
            if entry is None:
                self._entries[slot] = _Entry(fingerprint, self._clock())
                while len(self._entries) > self._max_entries:
                    self._entries.popitem(last=False)  # evict oldest
                return Claim(ClaimResult.CLAIMED)
            if entry.fingerprint != fingerprint:
                return Claim(ClaimResult.MISMATCH)
            if entry.response is None:
                return Claim(ClaimResult.IN_FLIGHT)
            return Claim(ClaimResult.REPLAY, entry.response)

    async def complete(self, scope: str, key: str, response: StoredResponse) -> None:
        async with self._lock:
            entry = self._entries.get((scope, key))
            if entry is not None:
                entry.response = response
                entry.created_at = self._clock()

    async def release(self, scope: str, key: str) -> None:
        async with self._lock:
            entry = self._entries.get((scope, key))
            if entry is not None and entry.response is None:
                del self._entries[(scope, key)]


# --------------------------------------------------------------------------- postgres store


class PostgresIdempotencyStore:
    """Store shared by every replica. Table: ``platform.idempotency_keys`` (see the
    ``fd200001ce01`` migration). Each call is its own short transaction on its own session, so a
    claim is visible to other replicas immediately and never rides on the request's transaction.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        ttl_seconds: float = 86_400.0,
        in_flight_timeout_seconds: float = 120.0,
    ) -> None:
        self._factory = session_factory
        self._ttl = float(ttl_seconds)
        self._stale = float(in_flight_timeout_seconds)

    async def claim(self, scope: str, key: str, fingerprint: str) -> Claim:
        async with self._factory.begin() as session:
            # Drop an expired entry, or an in-flight one whose owner evidently died.
            await session.execute(
                text(
                    "DELETE FROM platform.idempotency_keys "
                    "WHERE scope = :scope AND key = :key AND (expires_at < now() OR "
                    "(state = 'in_progress' AND "
                    "created_at < now() - make_interval(secs => :stale)))"
                ),
                {"scope": scope, "key": key, "stale": self._stale},
            )
            inserted = (
                await session.execute(
                    text(
                        "INSERT INTO platform.idempotency_keys "
                        "(scope, key, fingerprint, state, expires_at) "
                        "VALUES (:scope, :key, :fp, 'in_progress', "
                        "now() + make_interval(secs => :ttl)) "
                        "ON CONFLICT (scope, key) DO NOTHING RETURNING 1"
                    ),
                    {"scope": scope, "key": key, "fp": fingerprint, "ttl": self._ttl},
                )
            ).first()
            if inserted is not None:
                return Claim(ClaimResult.CLAIMED)
            row = (
                await session.execute(
                    text(
                        "SELECT fingerprint, state, status_code, headers, body "
                        "FROM platform.idempotency_keys WHERE scope = :scope AND key = :key"
                    ),
                    {"scope": scope, "key": key},
                )
            ).first()
        if row is None:  # deleted between the insert conflict and the read: treat as running
            return Claim(ClaimResult.IN_FLIGHT)
        if row.fingerprint != fingerprint:
            return Claim(ClaimResult.MISMATCH)
        if row.state != "completed" or row.status_code is None:
            return Claim(ClaimResult.IN_FLIGHT)
        headers = row.headers if isinstance(row.headers, list) else json.loads(row.headers)
        return Claim(
            ClaimResult.REPLAY,
            StoredResponse(
                status_code=row.status_code,
                headers=tuple((str(k), str(v)) for k, v in headers),
                body=bytes(row.body),
            ),
        )

    async def complete(self, scope: str, key: str, response: StoredResponse) -> None:
        async with self._factory.begin() as session:
            await session.execute(
                text(
                    "UPDATE platform.idempotency_keys SET state = 'completed', "
                    "status_code = :status, headers = CAST(:headers AS jsonb), body = :body "
                    "WHERE scope = :scope AND key = :key"
                ),
                {
                    "scope": scope,
                    "key": key,
                    "status": response.status_code,
                    "headers": json.dumps([list(h) for h in response.headers]),
                    "body": response.body,
                },
            )

    async def release(self, scope: str, key: str) -> None:
        async with self._factory.begin() as session:
            await session.execute(
                text(
                    "DELETE FROM platform.idempotency_keys "
                    "WHERE scope = :scope AND key = :key AND state = 'in_progress'"
                ),
                {"scope": scope, "key": key},
            )

    async def purge_expired(self) -> int:
        """Deletes expired rows (keys never reused are otherwise only cleaned lazily). Meant for
        the scheduler's retention pass; returns the number of rows removed."""
        async with self._factory.begin() as session:
            result = await session.execute(
                text("DELETE FROM platform.idempotency_keys WHERE expires_at < now()")
            )
            return int(result.rowcount or 0)  # type: ignore[attr-defined]


# -------------------------------------------------------------------------------- middleware

StoreProvider = Callable[[], IdempotencyStore | None]


def _problem(
    status: int, slug: str, title: str, detail: str, request_headers: dict[str, str]
) -> JSONResponse:
    headers = {"Retry-After": "1"} if status == 409 else {}
    return JSONResponse(
        status_code=status,
        content={
            "type": f"{_PROBLEM_BASE_URI}/{slug}",
            "title": title,
            "status": status,
            "detail": detail,
            "trace_id": request_headers.get("x-trace-id", ""),
        },
        media_type="application/problem+json",
        headers=headers,
    )


class IdempotencyMiddleware:
    """Pure ASGI middleware (not ``BaseHTTPMiddleware``) so the request body can be read for the
    fingerprint and handed to the application unchanged."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        store_provider: StoreProvider,
        max_body_bytes: int = 1_048_576,
    ) -> None:
        self.app = app
        self._store_provider = store_provider
        self._max_body = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in MUTATING_METHODS:
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        key = headers.get(IDEMPOTENCY_HEADER)
        store = self._store_provider() if key is not None else None
        if key is None or store is None:
            await self.app(scope, receive, send)
            return
        if not _KEY_PATTERN.match(key):
            response = _problem(
                400,
                "invalid-idempotency-key",
                "Invalid Idempotency-Key",
                "Idempotency-Key must be 1-255 printable ASCII characters with no spaces.",
                headers,
            )
            await response(scope, receive, send)
            return

        buffered, body, complete = await self._read_body(receive)
        replay_receive = _replaying_receive(buffered, receive)
        if not complete:
            logger.warning("idempotency_skipped_large_body", path=scope["path"])
            await self.app(scope, replay_receive, send)
            return

        caller = caller_scope(headers.get("authorization"))
        fingerprint = request_fingerprint(
            scope["method"], scope["path"], scope.get("query_string", b""), body
        )
        claim = await store.claim(caller, key, fingerprint)

        if claim.result is ClaimResult.REPLAY and claim.response is not None:
            await _send_stored(claim.response, send)
            return
        if claim.result is ClaimResult.IN_FLIGHT:
            response = _problem(
                409,
                "idempotency-key-in-use",
                "Request already in progress",
                "A request with this Idempotency-Key is still being processed. Retry shortly.",
                headers,
            )
            await response(scope, receive, send)
            return
        if claim.result is ClaimResult.MISMATCH:
            response = _problem(
                422,
                "idempotency-key-reuse",
                "Idempotency-Key reused for a different request",
                "This Idempotency-Key was already used with a different method, path or body.",
                headers,
            )
            await response(scope, receive, send)
            return

        await self._run_and_store(scope, replay_receive, send, store, caller, key)

    async def _read_body(self, receive: Receive) -> tuple[list[Message], bytes, bool]:
        """Reads the body up to ``max_body_bytes``. Returns (messages read, body, fully read)."""
        messages: list[Message] = []
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                return messages, b"".join(chunks), False  # disconnect: nothing to key on
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self._max_body:
                return messages, b"", False
            chunks.append(chunk)
            if not message.get("more_body", False):
                return messages, b"".join(chunks), True

    async def _run_and_store(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        store: IdempotencyStore,
        caller: str,
        key: str,
    ) -> None:
        status_code = 500
        response_headers: list[tuple[str, str]] = []
        chunks: list[bytes] = []
        size = 0
        too_big = False

        async def capture(message: Message) -> None:
            nonlocal status_code, response_headers, size, too_big
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_headers = [
                    (k.decode("latin-1"), v.decode("latin-1"))
                    for k, v in message.get("headers", [])
                    if k.decode("latin-1").lower() not in _SKIPPED_RESPONSE_HEADERS
                ]
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > self._max_body:
                    too_big = True
                else:
                    chunks.append(chunk)
            await send(message)

        try:
            await self.app(scope, receive, capture)
        except BaseException:
            await _safe(store.release(caller, key))
            raise
        if status_code >= 500 or too_big:
            await _safe(store.release(caller, key))
            return
        await _safe(
            store.complete(
                caller, key, StoredResponse(status_code, tuple(response_headers), b"".join(chunks))
            )
        )


def _replaying_receive(buffered: list[Message], receive: Receive) -> Receive:
    """Hands the already-read request messages back to the application, then falls through to the
    real ``receive`` (for a large body's remainder, and for the disconnect event)."""
    pending = list(buffered)

    async def replay() -> Message:
        if pending:
            return pending.pop(0)
        return await receive()

    return replay


async def _send_stored(response: StoredResponse, send: Send) -> None:
    headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in response.headers]
    headers.append((REPLAY_HEADER.encode(), b"true"))
    await send({"type": "http.response.start", "status": response.status_code, "headers": headers})
    await send({"type": "http.response.body", "body": response.body})


_store: IdempotencyStore | None = None


def get_idempotency_store() -> IdempotencyStore | None:
    """The process-wide store chosen by settings, or ``None`` when idempotency is switched off.
    Built lazily on first use so importing the app never touches settings or the database."""
    global _store
    settings = get_settings()
    if not settings.idempotency_enabled:
        return None
    if _store is None:
        if settings.idempotency_backend == "postgres":
            _store = PostgresIdempotencyStore(
                get_session_factory(), ttl_seconds=settings.idempotency_ttl_seconds
            )
        else:
            _store = InMemoryIdempotencyStore(ttl_seconds=settings.idempotency_ttl_seconds)
    return _store


async def _safe(operation: Awaitable[None]) -> None:
    """A store failure after the handler ran must not turn a successful request into an error."""
    try:
        await operation
    except Exception:
        logger.warning("idempotency_store_error", exc_info=True)
