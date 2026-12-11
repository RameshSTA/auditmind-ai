"""Skill packs, hooks, compaction and subagent routes answer 404 unless the flag is on."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute

from agent_orchestrator.interface.dependencies import require_experimental_features
from agent_orchestrator.routes_reasoning import register_reasoning_routes
from agent_orchestrator.routes_skills import register_skills_routes
from agent_orchestrator.shared.settings import Settings

_GATED = ("/skills", "/hooks/", "/compact", "/subagents")


def _app() -> FastAPI:
    app = FastAPI()
    register_skills_routes(app)
    register_reasoning_routes(app)
    return app


def test_flag_defaults_off() -> None:
    assert Settings().experimental_features_enabled is False


def test_dependency_404_when_off_and_passes_when_on() -> None:
    with pytest.raises(HTTPException) as exc:
        require_experimental_features(Settings(experimental_features_enabled=False))
    assert exc.value.status_code == 404
    assert require_experimental_features(Settings(experimental_features_enabled=True)) is None


def test_gated_routes_carry_the_dependency_and_core_ones_do_not() -> None:
    gated_count = 0
    for route in _app().routes:
        if not isinstance(route, APIRoute):
            continue
        path = route.path
        deps = [d.call for d in route.dependant.dependencies]
        has = require_experimental_features in deps
        if any(g in path for g in _GATED):
            gated_count += 1
            assert has, path
        elif path.startswith("/v1/constitution") or path.endswith("/reasoning"):
            assert not has, path
    assert gated_count >= 12
