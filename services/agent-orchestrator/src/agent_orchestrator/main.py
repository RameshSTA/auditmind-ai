"""Composition root for the Agent Orchestration service, deployed separately from ``apps/api``.

This module's only job is wiring settings, logging, exception handlers, and routes together — it
contains no business logic of its own, the same restraint ``apps/api``'s ``main.py`` holds itself
to.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from agent_orchestrator.infrastructure.checkpointer import (
    close_checkpointer,
    get_checkpointer_backend,
    init_checkpointer,
)
from agent_orchestrator.routes_evals import register_evals_routes
from agent_orchestrator.routes_models import register_models_routes
from agent_orchestrator.routes_ray import register_ray_routes
from agent_orchestrator.routes_reasoning import register_reasoning_routes
from agent_orchestrator.routes_runs import register_runs_routes
from agent_orchestrator.routes_skills import register_skills_routes
from agent_orchestrator.routes_usage_prompts import register_usage_prompts_routes
from agent_orchestrator.shared.auth import AuthenticatedUser, JWKSClient, get_current_user
from agent_orchestrator.shared.database import get_engine
from agent_orchestrator.shared.errors import (
    AgentOrchestratorError,
    agent_orchestrator_error_handler,
    unhandled_exception_handler,
)
from agent_orchestrator.shared.logging import configure_logging, get_logger
from agent_orchestrator.shared.rate_limit import default_limiter
from agent_orchestrator.shared.settings import get_settings, validate_startup_configuration
from agent_orchestrator.shared.telemetry import (
    configure_providers,
    current_trace_id,
    instrument_app,
    shutdown_telemetry,
)

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Process startup/shutdown. Runs once per process, not per request or per test."""
    settings = get_settings()
    # Fail fast, before serving anything: dev-auth outside local dev must
    # never reach a running process (see shared/settings.py).
    validate_startup_configuration(settings)
    configure_logging(settings.log_level)
    tracer_provider, meter_provider = configure_providers(settings)
    app.state.jwks_client = JWKSClient(jwks_uri=settings.entra_jwks_uri)
    # Durable checkpoints: the investigation graph's HITL pauses must survive a restart,
    # so the Postgres checkpointer is initialised here (once per process) and closed on
    # shutdown. If Postgres is unreachable it falls back to the shared in-memory saver
    # with a warning — the service still boots, it just loses HITL durability.
    await init_checkpointer(settings)
    logger.info(
        "startup_complete",
        environment=settings.environment,
        llm_provider_configured=settings.llm_provider_configured,
        checkpointer_backend=get_checkpointer_backend(),
    )
    yield
    shutdown_telemetry(tracer_provider, meter_provider)
    await close_checkpointer()
    logger.info("shutdown_complete")


_RATE_LIMIT_EXEMPT_PATHS = frozenset({"/healthz", "/readyz"})


def create_app() -> FastAPI:
    """Builds the FastAPI application. A function, not a module-level side effect, so tests can
    construct independent app instances (the same convention ``apps/api`` uses)."""
    app = FastAPI(
        title="AuditMind AI — Agent Orchestration",
        version="0.1.0",
        lifespan=lifespan,
    )

    # Must run here, immediately after construction and before any `@app.middleware`
    # is registered below — same ordering rule as apps/api (see
    # shared/telemetry.py): OTel's span-creating middleware has to be outermost.
    instrument_app(app)

    app.add_exception_handler(AgentOrchestratorError, agent_orchestrator_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)

    @app.middleware("http")
    async def bind_trace_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Binds a trace id to every log line for this request and echoes it back in the response
        header — the same contract ``apps/api`` establishes, so a trace id a caller sees from
        either service is the same kind of thing. Prefers the real OTel trace id
        (``current_trace_id()``) over a fresh uuid4, exactly as apps/api does."""
        trace_id = request.headers.get("x-trace-id") or current_trace_id() or str(uuid.uuid4())
        request.state.trace_id = trace_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=trace_id, path=request.url.path)
        response = await call_next(request)
        response.headers["x-trace-id"] = trace_id
        # Security headers (optimisation, 29 Nov 2026) — same set as apps/api's
        # main.py, so both services present the same response contract.
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["x-frame-options"] = "DENY"
        response.headers["referrer-policy"] = "no-referrer"
        response.headers["cross-origin-opener-policy"] = "same-origin"
        return response

    @app.middleware("http")
    async def limit_by_ip(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Per-IP bucket for every request, authenticated or not — the same
        backstop ``apps/api`` runs (see its ``main.py``). Per-user and
        per-engagement buckets need verified identity/membership, so they
        live in ``interface/dependencies.py`` instead. ``/healthz`` and ``/readyz`` are
        exempt so the orchestrator's probes can never be rate-limited into a
        restart loop."""
        if request.url.path not in _RATE_LIMIT_EXEMPT_PATHS:
            settings = get_settings()
            if settings.rate_limit_enabled:
                client_ip = request.client.host if request.client else "unknown"
                key = f"ip:{client_ip}"
                if not await default_limiter.allow(
                    key, limit=settings.rate_limit_per_ip_per_minute
                ):
                    retry_after = await default_limiter.retry_after_seconds(key)
                    return JSONResponse(
                        status_code=429,
                        content={
                            "type": "https://auditmind.ai/errors/rate-limit-exceeded",
                            "title": "Too many requests",
                            "status": 429,
                            "detail": (
                                f"Rate limit exceeded for this client "
                                f"({settings.rate_limit_per_ip_per_minute} "
                                "requests/minute). Slow down and retry."
                            ),
                            "trace_id": str(getattr(request.state, "trace_id", "")),
                        },
                        media_type="application/problem+json",
                        headers={"Retry-After": str(int(retry_after))},
                    )
        return await call_next(request)

    @app.get("/healthz", tags=["health"])
    async def liveness() -> dict[str, str]:
        """Liveness probe: the process is up. Checks nothing else."""
        return {"status": "alive"}

    @app.get("/readyz", tags=["health"])
    async def readiness() -> JSONResponse:
        """Readiness probe: verifies the database is actually reachable."""
        try:
            engine = get_engine()
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as exc:
            logger.warning("readiness_check_failed", error=str(exc))
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    @app.get("/v1/me", tags=["identity"])
    async def whoami(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, object]:
        """Returns the caller's validated identity — an end-to-end smoke test for the auth
        middleware, mirroring ``apps/api``'s identical endpoint."""
        return {"subject": user.subject, "roles": sorted(user.roles), "tenant_id": user.tenant_id}

    register_runs_routes(app)
    register_ray_routes(app)
    register_usage_prompts_routes(app)
    register_models_routes(app)
    register_evals_routes(app)
    register_reasoning_routes(app)
    register_skills_routes(app)

    return app


app = create_app()
