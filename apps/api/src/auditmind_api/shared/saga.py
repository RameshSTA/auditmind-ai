"""Saga: a multi-step workflow where each step can be undone if a later one fails.

A saga runs steps in order. Each step has an ``action`` and, optionally, a ``compensate`` that
undoes it. If step N fails, the compensations of steps N-1 down to 1 run in reverse order and the
saga raises :class:`SagaFailed`. A step that failed is not compensated (it never completed); its
own action must clean up after itself.

Use it where a workflow touches several systems that cannot share one database transaction (an
accounting API call, then a database write, then a graph write). Compensations must be safe to
run more than once and must not depend on the failing step's side effects.

Compensation errors do not stop the unwinding: every remaining compensation still runs, and the
errors are listed on :class:`SagaFailed.compensation_errors` so an operator can finish by hand.
This runs in one process; it does not survive a crash mid-saga. For that, drive each step from a
durable job (``shared/jobs.py``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

Context = dict[str, Any]
Action = Callable[[Context], Awaitable[None]]


@dataclass(frozen=True)
class SagaStep:
    name: str
    action: Action
    compensate: Action | None = None


class SagaFailed(Exception):
    def __init__(
        self,
        failed_step: str,
        cause: Exception,
        compensated: list[str],
        compensation_errors: list[tuple[str, Exception]],
    ) -> None:
        super().__init__(f"saga failed at step '{failed_step}': {cause}")
        self.failed_step = failed_step
        self.cause = cause
        self.compensated = compensated
        self.compensation_errors = compensation_errors


@dataclass
class Saga:
    steps: list[SagaStep] = field(default_factory=list)

    def step(self, name: str, action: Action, compensate: Action | None = None) -> Saga:
        self.steps.append(SagaStep(name, action, compensate))
        return self

    async def run(self, context: Context | None = None) -> Context:
        """Runs every step with a shared ``context`` dict (steps pass data forward through it).
        Returns the context on success; raises :class:`SagaFailed` after unwinding on failure."""
        ctx: Context = context if context is not None else {}
        done: list[SagaStep] = []
        for step in self.steps:
            try:
                await step.action(ctx)
            except Exception as exc:
                logger.warning("saga_step_failed", step=step.name, error=type(exc).__name__)
                compensated, errors = await self._unwind(done, ctx)
                raise SagaFailed(step.name, exc, compensated, errors) from exc
            done.append(step)
        return ctx

    async def _unwind(
        self, done: list[SagaStep], ctx: Context
    ) -> tuple[list[str], list[tuple[str, Exception]]]:
        compensated: list[str] = []
        errors: list[tuple[str, Exception]] = []
        for step in reversed(done):
            if step.compensate is None:
                continue
            try:
                await step.compensate(ctx)
                compensated.append(step.name)
            except Exception as exc:
                logger.error("saga_compensation_failed", step=step.name, exc_info=True)
                errors.append((step.name, exc))
        return compensated, errors
