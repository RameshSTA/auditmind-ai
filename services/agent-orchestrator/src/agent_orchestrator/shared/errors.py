"""RFC 7807 (``application/problem+json``) error envelope.

Same contract as ``apps/api``'s ``shared/errors.py``: domain/application code raises a typed
subclass of :class:`AgentOrchestratorError`; the exception handlers registered here are the only
place that turns an exception into an HTTP response. Application and domain code never construct a
``JSONResponse`` or reach for an HTTP status code directly.

The one addition specific to this service is :class:`LlmProviderNotConfiguredError` (503) — the
typed error every LLM-calling node raises when the configured provider's API key
(``AGENT_LLM_API_KEY``) is not present, so a run that reaches a model call in an unconfigured
environment fails with a clear, documented 503 rather than a raw provider authentication
traceback (see the module docstring in ``infrastructure/llm_client.py``).
"""

from __future__ import annotations

import uuid

import structlog
from fastapi import Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

logger = structlog.get_logger(__name__)

_PROBLEM_BASE_URI = "https://auditmind.ai/errors"


class ProblemDetail(BaseModel):
    """The RFC 7807 response body shape."""

    type: str
    title: str
    status: int
    detail: str
    trace_id: str


class AgentOrchestratorError(Exception):
    """Base class for every domain exception raised anywhere in this service.

    Never raised directly — always through one of its subclasses below, each of which fixes the
    ``type_slug``, ``title``, and HTTP status that subclass maps to.
    """

    type_slug: str = "internal-error"
    title: str = "Internal error"
    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotFoundError(AgentOrchestratorError):
    type_slug = "not-found"
    title = "Resource not found"
    status_code = status.HTTP_404_NOT_FOUND


class AuthenticationError(AgentOrchestratorError):
    type_slug = "authentication-error"
    title = "Authentication required"
    status_code = status.HTTP_401_UNAUTHORIZED


class AuthorizationError(AgentOrchestratorError):
    type_slug = "authorization-error"
    title = "Access denied"
    status_code = status.HTTP_403_FORBIDDEN


class ValidationError(AgentOrchestratorError):
    type_slug = "validation-error"
    title = "Validation error"
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY


class RateLimitError(AgentOrchestratorError):
    """429 — the caller exceeded a rate limit (per-user, per-engagement, or per-IP).

    Carries ``retry_after_seconds`` so the handler can set the ``Retry-After``
    header; the RFC 7807 body itself stays the standard shape.
    """

    type_slug = "rate-limit-exceeded"
    title = "Too many requests"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS

    def __init__(self, detail: str, *, retry_after_seconds: float = 60.0) -> None:
        super().__init__(detail)
        self.retry_after_seconds = retry_after_seconds


class BudgetExceededError(AgentOrchestratorError):
    """429 — the engagement's configured daily AI spend limit is already
    exceeded (trailing 24h, priced from the gateway config). A spend limit,
    not a rate limit: the run or chat turn is refused before any model call
    is made, so no further spend accrues. The caller raises the limit
    (``PUT .../ai-config``) or waits for the window to roll — the error
    message says which. Distinct from :class:`RateLimitError` so a spend
    refusal is filterable in the logs as its own class."""

    type_slug = "budget-exceeded"
    title = "Daily AI spend limit exceeded"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS


class GuardrailViolationError(AgentOrchestratorError):
    """A hard Guardrail stop — never retried, surfaced as a 422 to the caller and (in a fuller
    build) alerted to governance. Distinct from a validation error so a guardrail event is
    filterable in the logs as its own class."""

    type_slug = "guardrail-violation"
    title = "Guardrail violation"
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY


class UpstreamApiError(AgentOrchestratorError):
    """apps/api rejected or could not be reached for a RAG tool call
    (``infrastructure/api_client.py`` — ``hybrid_search``/``submit_finding_draft``). 502 (Bad
    Gateway): this service is healthy, the caller's request was valid, but the upstream it depends
    on for real evidence failed — distinct from this service's own validation/auth errors."""

    type_slug = "upstream-api-error"
    title = "Upstream API error"
    status_code = status.HTTP_502_BAD_GATEWAY


class LlmProviderNotConfiguredError(AgentOrchestratorError):
    """No provider API key is configured, so the gateway cannot make a model call.

    503 (Service Unavailable) rather than 500: the service itself is healthy and correctly wired —
    it is a required piece of *configuration* that is absent, exactly the condition 503 exists for.
    This is the error the whole 'built but unverifiable without a key' boundary funnels through.
    """

    type_slug = "llm-provider-not-configured"
    title = "LLM provider not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class VisionNotConfiguredError(AgentOrchestratorError):
    """The vision second reader is disabled, so no vision model may be called.

    503, like the unconfigured-provider error: the service is healthy, an operator has simply not
    enabled the vision leg (``AGENT_VISION_ENABLED``). A disabled reader never fabricates a
    reading — the caller records the page as not read, and the page waits in the review queue.
    """

    type_slug = "vision-not-configured"
    title = "Vision second reader not configured"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class KillSwitchActiveError(AgentOrchestratorError):
    """The admin kill-switch is engaged: no agent run may start or resume and
    no LLM call may be made until an Admin disengages it.

    503, like the unconfigured-provider error: the service is healthy, an
    operator deliberately stopped model work. The kill-switch event history
    (``agent.kill_switch_events``) is the audit record of who engaged it and why.
    """

    type_slug = "kill-switch-active"
    title = "Kill-switch active: agent runs and LLM calls are halted"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class RunKilledError(AgentOrchestratorError):
    """A graph execution was force-killed while mid-flight (kill-switch, or
    a per-run kill). Raised inside the driving coroutine when the kill event
    is observed between node executions; the orchestrator catches it,
    persists the run as ``killed`` with its partial step trace, and reports
    the killed run rather than failing it. 409: the run is in a terminal
    state that conflicts with continuing it, not a server fault.
    """

    type_slug = "run-killed"
    title = "Agent run was killed while in flight"
    status_code = status.HTTP_409_CONFLICT


def _trace_id_from(request: Request) -> str:
    return str(getattr(request.state, "trace_id", None) or uuid.uuid4())


async def agent_orchestrator_error_handler(
    request: Request, exc: AgentOrchestratorError
) -> JSONResponse:
    """Maps any :class:`AgentOrchestratorError` to its RFC 7807 response.

    5xx-mapped exceptions are logged at ERROR (a real system problem); 4xx-mapped exceptions at
    INFO (an expected, handled client condition). A 503 configuration error is logged at WARNING —
    it is neither a client mistake nor a system fault, it is an operator/deployment gap worth
    surfacing more prominently than an INFO line but not as an ERROR page.
    """
    trace_id = _trace_id_from(request)

    if exc.status_code >= 500 and exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
        logger.error(
            "unhandled_domain_error", error_type=exc.type_slug, trace_id=trace_id, detail=exc.detail
        )
    elif exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
        logger.warning(
            "service_unavailable", error_type=exc.type_slug, trace_id=trace_id, detail=exc.detail
        )
    else:
        logger.info(
            "handled_domain_error", error_type=exc.type_slug, trace_id=trace_id, detail=exc.detail
        )

    problem = ProblemDetail(
        type=f"{_PROBLEM_BASE_URI}/{exc.type_slug}",
        title=exc.title,
        status=exc.status_code,
        detail=exc.detail,
        trace_id=trace_id,
    )
    headers = (
        {"Retry-After": str(int(exc.retry_after_seconds))}
        if isinstance(exc, RateLimitError)
        else None
    )
    return JSONResponse(
        status_code=exc.status_code,
        content=problem.model_dump(),
        media_type="application/problem+json",
        headers=headers,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Backstop for any exception that is *not* an :class:`AgentOrchestratorError`.

    Never leaks the original exception message or a stack trace to the client — only the trace id,
    which is what support/on-call use to find the real detail in the logs.
    """
    trace_id = _trace_id_from(request)
    logger.error("unhandled_exception", trace_id=trace_id, exc_info=exc)

    problem = ProblemDetail(
        type=f"{_PROBLEM_BASE_URI}/internal-error",
        title="Internal error",
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="An unexpected error occurred. Reference the trace id when contacting support.",
        trace_id=trace_id,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=problem.model_dump(),
        media_type="application/problem+json",
    )
