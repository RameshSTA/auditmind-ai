"""The gold-marts endpoint is cached per engagement and serves identical JSON on hit and miss."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from auditmind_api.dashboards.interface.router import get_gold_marts
from auditmind_api.shared.cache import get_cache


class _Service:
    def __init__(self) -> None:
        self.calls = 0

    async def get_gold_marts(self, engagement_id: str) -> dict[str, Any]:
        self.calls += 1
        return {
            "engagement_id": engagement_id,
            "total": Decimal("12.50"),
            "at": datetime(2026, 12, 1, tzinfo=UTC),
        }


async def test_second_call_is_served_from_cache_with_identical_json() -> None:
    get_cache.cache_clear()
    service = _Service()
    member: Any = SimpleNamespace(engagement_id="eng-cache-1")
    first = await get_gold_marts(membership=member, dashboard_service=service)  # type: ignore[arg-type]
    second = await get_gold_marts(membership=member, dashboard_service=service)  # type: ignore[arg-type]
    assert service.calls == 1
    assert first == second
    assert first["total"] == 12.5
    assert first["at"] == "2026-12-01T00:00:00+00:00"


async def test_cache_is_per_engagement() -> None:
    get_cache.cache_clear()
    service = _Service()
    a: Any = SimpleNamespace(engagement_id="eng-a")
    b: Any = SimpleNamespace(engagement_id="eng-b")
    ra = await get_gold_marts(membership=a, dashboard_service=service)  # type: ignore[arg-type]
    rb = await get_gold_marts(membership=b, dashboard_service=service)  # type: ignore[arg-type]
    assert service.calls == 2
    assert ra["engagement_id"] == "eng-a"
    assert rb["engagement_id"] == "eng-b"
