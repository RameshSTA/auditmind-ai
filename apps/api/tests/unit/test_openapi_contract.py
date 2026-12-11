"""Contract test: the API's public routes must not change by accident.

The web app and the agent service call these routes, so adding, removing or renaming one is a
contract change. This test compares the live route table with a committed snapshot.

On an intended change, regenerate the snapshot and commit it with the change:

    python tests/unit/test_openapi_contract.py
"""

from __future__ import annotations

import json
from pathlib import Path

SNAPSHOT = Path(__file__).with_name("openapi_routes.snapshot.json")


def current_routes() -> list[str]:
    from fastapi.routing import APIRoute

    from auditmind_api.main import app

    routes = {
        f"{method} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
        if method not in {"HEAD", "OPTIONS"}
    }
    return sorted(routes)


def test_route_table_matches_snapshot() -> None:
    expected = json.loads(SNAPSHOT.read_text())
    actual = current_routes()
    added = sorted(set(actual) - set(expected))
    removed = sorted(set(expected) - set(actual))
    assert not added and not removed, (
        f"API routes changed. Added: {added}. Removed: {removed}. "
        "If this is intended, run: python tests/unit/test_openapi_contract.py"
    )


if __name__ == "__main__":
    SNAPSHOT.write_text(json.dumps(current_routes(), indent=2) + "\n")
    print(f"wrote {SNAPSHOT} ({len(current_routes())} routes)")
