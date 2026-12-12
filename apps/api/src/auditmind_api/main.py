"""Composition root.

This module's only job is wiring settings, logging, exception handlers, middleware, and routers
together — it contains no business logic and no route bodies of its own. Each bounded context
contributes an ``APIRouter`` from its own ``interface/router.py`` (route handlers that used to
live inline in this one file now live in their owning context's package); this file only lists
them.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from auditmind_api.accounting_sync.application.services import AccountingSyncService
from auditmind_api.accounting_sync.interface.dependencies import (
    get_accounting_sync_service,
)
from auditmind_api.accounting_sync.interface.router import (
    router as accounting_sync_router,
)
from auditmind_api.audit_trail.interface.router import router as audit_trail_router
from auditmind_api.catalog.interface.governed_router import router as governed_catalog_router
from auditmind_api.catalog.interface.router import router as catalog_router
from auditmind_api.composition.accounting_risk_bridges import (
    build_accounting_sync_service,
)
from auditmind_api.composition.mcp_bridges import build_mcp_service
from auditmind_api.composition.pbc_bridges import build_pbc_service
from auditmind_api.composition.scheduler_wiring import build_scheduler_service
from auditmind_api.composition.xero_risk_bridges import build_xero_sync_service
from auditmind_api.dashboards.interface.router import router as dashboards_router
from auditmind_api.etl.interface.router import router as etl_router
from auditmind_api.identity.interface.auth_router import router as auth_wave_router
from auditmind_api.identity.interface.router import router as identity_router
from auditmind_api.ingestion.interface.layout_router import (
    router as ingestion_layout_router,
)
from auditmind_api.ingestion.interface.router import router as ingestion_router
from auditmind_api.investigations.interface.router import router as investigations_router
from auditmind_api.kg.interface.router import router as kg_router
from auditmind_api.mcp.application.services import McpService
from auditmind_api.mcp.interface.dependencies import get_mcp_service
from auditmind_api.mcp.interface.router import router as mcp_router
from auditmind_api.pbc.application.services import PbcService
from auditmind_api.pbc.interface.dependencies import get_pbc_service
from auditmind_api.pbc.interface.router import router as pbc_router
from auditmind_api.query.interface.router import router as query_router
from auditmind_api.reporting.interface.router import router as reporting_router
from auditmind_api.retrieval.interface.router import router as retrieval_router
from auditmind_api.risk.interface.router import router as risk_router
from auditmind_api.scheduler.application.services import SchedulerService
from auditmind_api.scheduler.interface.dependencies import get_scheduler_service
from auditmind_api.scheduler.interface.router import router as scheduler_router
from auditmind_api.shared.auth import AuthenticatedUser, JWKSClient, require_role
from auditmind_api.shared.database import get_db_session, get_engine
from auditmind_api.shared.errors import (
    AuditMindError,
    auditmind_error_handler,
    unhandled_exception_handler,
)
from auditmind_api.shared.idempotency import IdempotencyMiddleware, get_idempotency_store
from auditmind_api.shared.logging import configure_logging, get_logger
from auditmind_api.shared.neo4j import close_neo4j_driver
from auditmind_api.shared.rate_limit import default_limiter
from auditmind_api.shared.settings import Settings, get_settings, validate_startup_configuration
from auditmind_api.shared.telemetry import (
    configure_providers,
    current_trace_id,
    instrument_app,
    shutdown_telemetry,
)
from auditmind_api.trust.interface.router import router as trust_router
from auditmind_api.xero_sync.application.services import XeroSyncService
from auditmind_api.xero_sync.interface.dependencies import get_xero_sync_service
from auditmind_api.xero_sync.interface.router import router as xero_sync_router

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Process startup/shutdown. Runs once per process, not per request or per test.

    ``configure_providers`` (not just ``instrument_app``, already called in ``create_app``) runs
    here deliberately — see ``shared/telemetry.py``'s own module docstring for why constructing
    the real providers (each with a live background export thread) has to wait for an app that's
    actually starting, not every app object that merely gets constructed (e.g. ``main.py``'s own
    module-level ``app = create_app()``, built on every import for uvicorn's entrypoint string but
    never actually run in most test processes).
    """
    settings = get_settings()
    # Fail fast, before serving anything: dev-auth outside local dev must
    # never reach a running process (see shared/settings.py).
    validate_startup_configuration(settings)
    configure_logging(settings.log_level)
    tracer_provider, meter_provider = configure_providers(settings)
    app.state.jwks_client = JWKSClient(jwks_uri=settings.entra_jwks_uri)
    logger.info("startup_complete", environment=settings.environment)
    yield
    shutdown_telemetry(tracer_provider, meter_provider)
    await close_neo4j_driver()
    logger.info("shutdown_complete")


_RATE_LIMIT_EXEMPT_PATHS = frozenset({"/healthz", "/readyz"})


def create_app() -> FastAPI:
    """Builds the FastAPI application. A function, not a module-level side effect, so tests can
    construct independent app instances with different lifespan/state where needed."""
    app = FastAPI(
        title="AuditMind AI — Core API",
        version="0.1.0",
        lifespan=lifespan,
    )

    # Must run here, immediately after construction and before any `@app.middleware` is
    # registered below — not deferred into `lifespan`. See `shared/telemetry.py`'s own module
    # docstring for why this specific call has to happen this early (Starlette middleware nesting
    # order) while the *provider* construction it depends on is deliberately deferred to
    # `lifespan` instead (avoiding a live background thread per module import).
    instrument_app(app)

    app.add_exception_handler(AuditMindError, auditmind_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)

    # Added before the @app.middleware blocks below, so it sits inside the trace-id and rate-limit
    # layers: a replayed response still counts against the rate limit and still gets a trace id.
    app.add_middleware(IdempotencyMiddleware, store_provider=get_idempotency_store)

    @app.middleware("http")
    async def bind_trace_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Binds a trace id to every log line emitted while handling this request and echoes it
        back in the response header so a client can quote it to support.

        Prefers the real OTel trace id (``current_trace_id()``) — the whole point of making "a
        log line and its OTel trace are always joinable" is defeated if this codebase's own
        request-scoped id and OTel's span id are two unrelated numbers. Falls back to a fresh
        uuid4 only if no span is active (confirmed this can happen: `FastAPIInstrumentor`'s ASGI
        span wraps *outside* this `@app.middleware` layer for the request as a whole, but a span
        is reliably active by the time this line runs — the fallback exists for defense, e.g. a
        test harness that never called `configure_telemetry`, not because it's expected in
        normal operation)."""
        trace_id = request.headers.get("x-trace-id") or current_trace_id() or str(uuid.uuid4())
        request.state.trace_id = trace_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(trace_id=trace_id, path=request.url.path)
        response = await call_next(request)
        response.headers["x-trace-id"] = trace_id
        # Security headers (optimisation, 29 Nov 2026): static, response-only values.
        # No API behaviour, auth, or caching changes — these headers only tell
        # browsers how to treat the response. CSP is deliberately not set here:
        # the API serves JSON, not HTML, and a wrong CSP would break nothing
        # but also protect nothing; the BFF (Next.js) owns page CSP if added.
        response.headers["x-content-type-options"] = "nosniff"
        response.headers["x-frame-options"] = "DENY"
        response.headers["referrer-policy"] = "no-referrer"
        response.headers["cross-origin-opener-policy"] = "same-origin"
        return response

    @app.middleware("http")
    async def limit_by_ip(request: Request, call_next):  # type: ignore[no-untyped-def]
        """Per-IP bucket for every request, authenticated or not.

        This is the only rate limit that can run in middleware: per-user and
        per-engagement buckets need the verified identity/membership, which
        only exist after the route's dependencies run (see
        ``identity/interface/dependencies.py``). The IP bucket is the
        unauthenticated-abuse backstop (login/register brute force, healthz
        floods); it never sees a user id and never makes an auth decision.
        Returns RFC 7807 429 with ``Retry-After``; ``/healthz`` and ``/readyz`` are
        exempt so the orchestrator's probes can never be rate-limited into a restart
        loop or into pulling a healthy replica out of rotation.
        """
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
        """Liveness probe: the process is up. Deliberately checks nothing else — a slow
        dependency should fail readiness, not cause Container Apps to restart a healthy
        process."""
        return {"status": "alive"}

    @app.get("/readyz", tags=["health"])
    async def readiness() -> JSONResponse:
        """Readiness probe: verifies the database is actually reachable, not just that the
        process started. A liveness-style "always 200" would have Container Apps keep routing
        traffic to a replica whose only database connection is down, which is exactly the failure
        readiness probes exist to catch (unlike ``/healthz``, which intentionally never checks
        downstream dependencies).
        """
        try:
            engine = get_engine()
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as exc:
            logger.warning("readiness_check_failed", error=str(exc))
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    @app.get("/v1/admin/ping", tags=["admin"])
    async def admin_ping(
        user: AuthenticatedUser = Depends(require_role("Admin")),
    ) -> dict[str, str]:
        """Demonstrates ``require_role`` end-to-end (RBAC) — a route only the Admin role may
        call. Kept here rather than moved into a context router: it isn't owned by any bounded
        context's business logic, it's a demonstration of a `shared/auth.py` mechanism."""
        return {"status": "ok", "subject": user.subject}

    app.include_router(identity_router)
    app.include_router(auth_wave_router)
    app.include_router(ingestion_router)
    app.include_router(ingestion_layout_router)
    app.include_router(reporting_router)
    app.include_router(risk_router)
    app.include_router(audit_trail_router)
    app.include_router(retrieval_router)
    app.include_router(kg_router)
    app.include_router(investigations_router)
    app.include_router(catalog_router)
    app.include_router(governed_catalog_router)
    app.include_router(dashboards_router)
    app.include_router(query_router)
    app.include_router(etl_router)
    app.include_router(xero_sync_router)
    app.include_router(accounting_sync_router)
    app.include_router(scheduler_router)
    app.include_router(pbc_router)
    app.include_router(trust_router)
    app.include_router(mcp_router)

    # Cross-context wiring for the Xero Sync service: its Risk bridges
    # (transaction import, rule scan, anomaly read) are built in the
    # composition root (auditmind_api.composition) because no bounded
    # context may import another, not even transitively. The context's own
    # dependency factory builds the service without bridges and fails closed;
    # this override replaces it with the wired service for every request the
    # app serves. Tests that mount the router standalone override
    # get_xero_sync_service with a fake instead, as usual.
    app.dependency_overrides[get_xero_sync_service] = _get_wired_xero_sync_service
    app.dependency_overrides[get_accounting_sync_service] = _get_wired_accounting_sync_service
    app.dependency_overrides[get_scheduler_service] = _get_wired_scheduler_service
    app.dependency_overrides[get_pbc_service] = _get_wired_pbc_service
    app.dependency_overrides[get_mcp_service] = _get_wired_mcp_service

    return app


def _get_wired_mcp_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> McpService:
    """The wired MCP service — same factory the composition root exposes,
    with its sub-dependencies resolved by FastAPI (overrides may declare
    their own ``Depends``)."""
    return build_mcp_service(session=session, settings=settings)


def _get_wired_pbc_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> PbcService:
    """The wired PBC service — same factory the composition root exposes,
    with its sub-dependencies resolved by FastAPI (overrides may declare
    their own ``Depends``)."""
    return build_pbc_service(session=session, settings=settings)


def _get_wired_accounting_sync_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AccountingSyncService:
    """The wired Accounting Sync service — same factory the composition root
    exposes, with its sub-dependencies resolved by FastAPI (overrides may
    declare their own ``Depends``)."""
    return build_accounting_sync_service(session=session, settings=settings)


def _get_wired_scheduler_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> SchedulerService:
    """The wired Scheduler service — same factory the composition root
    exposes, with its sub-dependencies resolved by FastAPI (overrides may
    declare their own ``Depends``)."""
    return build_scheduler_service(session=session, settings=settings)


def _get_wired_xero_sync_service(
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> XeroSyncService:
    """The wired Xero Sync service — same factory the composition root
    exposes, with its sub-dependencies resolved by FastAPI (overrides may
    declare their own ``Depends``)."""
    return build_xero_sync_service(session=session, settings=settings)


app = create_app()
