"""The agent's read-only search call retries fast transient failures and nothing else."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from agent_orchestrator.infrastructure import api_client as module
from agent_orchestrator.infrastructure.api_client import HttpApiClient
from agent_orchestrator.shared.errors import UpstreamApiError

ROW = {"chunk_id": "c1", "document_id": "d1", "text": "evidence", "rank": 1}
Handler = Callable[[httpx.Request], httpx.Response]


def _client(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> tuple[HttpApiClient, list[float]]:
    real = httpx.AsyncClient

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", factory)
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return HttpApiClient(base_url="http://api.test", bearer_token="t", sleep=sleep), sleeps


async def _search(client: HttpApiClient) -> Any:
    return await client.hybrid_search(engagement_id="e1", query="q")


async def test_a_503_is_retried_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def handler(_r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, json=[ROW])

    client, sleeps = _client(monkeypatch, handler)
    chunks = await _search(client)
    assert len(chunks) == 1 and calls["n"] == 3 and sleeps == [0.5, 1.0]


async def test_a_connection_error_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json=[ROW])

    client, _ = _client(monkeypatch, handler)
    assert len(await _search(client)) == 1 and calls["n"] == 2


async def test_gives_up_after_three_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def handler(_r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(502)

    client, _ = _client(monkeypatch, handler)
    with pytest.raises(UpstreamApiError):
        await _search(client)
    assert calls["n"] == 3


@pytest.mark.parametrize("status", [400, 401, 404, 500])
async def test_other_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    calls = {"n": 0}

    def handler(_r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(status)

    client, _ = _client(monkeypatch, handler)
    with pytest.raises(UpstreamApiError):
        await _search(client)
    assert calls["n"] == 1


async def test_a_read_timeout_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("slow", request=request)

    client, _ = _client(monkeypatch, handler)
    with pytest.raises(UpstreamApiError):
        await _search(client)
    assert calls["n"] == 1
