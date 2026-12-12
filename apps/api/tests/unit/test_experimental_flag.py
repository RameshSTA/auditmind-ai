"""The experimental MLOps routes answer 404 unless the feature flag is on."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException

from auditmind_api.risk.interface.dependencies import require_experimental_features
from auditmind_api.risk.interface.router import router
from auditmind_api.shared.settings import Settings

_GATED = ("risk/model-versions", "risk/playground", "risk/experiments", "risk/serving-endpoints")


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


def test_flag_defaults_off() -> None:
    assert Settings().experimental_features_enabled is False


def test_dependency_404_when_off_and_passes_when_on() -> None:
    with pytest.raises(HTTPException) as exc:
        require_experimental_features(Settings(experimental_features_enabled=False))
    assert exc.value.status_code == 404
    assert require_experimental_features(Settings(experimental_features_enabled=True)) is None


def test_every_gated_route_carries_the_dependency() -> None:
    app = _app()
    gated = [r for r in app.routes if any(g in getattr(r, "path", "") for g in _GATED)]
    assert len(gated) >= 15
    for route in gated:
        deps = [d.call for d in route.dependant.dependencies]  # type: ignore[attr-defined]
        assert require_experimental_features in deps, route.path  # type: ignore[attr-defined]


def test_core_risk_routes_are_not_gated() -> None:
    app = _app()
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.endswith("/risk/model-drift") or path.endswith("/risk/model-validation"):
            deps = [d.call for d in route.dependant.dependencies]  # type: ignore[attr-defined]
            assert require_experimental_features not in deps, path
