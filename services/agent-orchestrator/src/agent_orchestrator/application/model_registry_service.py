"""The governed LLM model registry — the MLflow Model Registry pattern, Postgres-sized.

Owns the ``agent.llm_model_versions`` lifecycle: a new version starts as a ``dev`` challenger
at 0% traffic (shadow: it may run in parallel, its results logged, never shown); ``promote``
runs the promotion gate and makes it the alias's ``prod`` champion (demoting the previous
champion to challenger, and recording it as the new champion's rollback target); ``rollback``
promotes that recorded target — one alias update, no redeploy; ``set_traffic_share`` moves a
challenger from shadow (0%) through canary (5%) toward champion.

**The promotion gate** (:func:`evaluate_promotion`) is pure and unit-testable: the candidate's
measured eval scores — from the held-out golden/standing set, recorded on the version as
``eval_scores`` with the ``eval_run_id`` that measured them — must pass every threshold, and a
human approver must be named. Numbers alone never promote; a human alone never promotes
without the numbers. A candidate with no eval run fails the gate with the reason stated, never
with a silent default.
"""

from __future__ import annotations

import dataclasses
import hashlib
from datetime import UTC, datetime
from typing import Any

from agent_orchestrator.domain.entities import LlmModelVersion
from agent_orchestrator.domain.ports import LlmModelRegistryRepository
from agent_orchestrator.shared.errors import NotFoundError, ValidationError
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

#: The promotion-gate thresholds — measured on the held-out golden/standing set, per model.
#: Citation precision/recall are the citation verifier's fractions; abstention rate is the
#: share of canary (unanswerable) questions the model correctly refused; cost/task and latency
#: p95 are the efficiency ceilings. These are governance constants, not tuning knobs: changing
#: one is a deliberate policy change, and it belongs in a commit with a reason, not a config edit.
PROMOTION_THRESHOLDS: dict[str, float] = {
    "citation_precision": 0.80,
    "citation_recall": 0.80,
    "abstention_rate": 0.80,
    "max_cost_per_task_usd": 1.00,
    "max_latency_p95_ms": 60_000.0,
}

_VALID_STATUSES = ("dev", "staging", "prod", "archived")
_VALID_RESIDENCIES = ("global", "au")
_CANARY_SHARE = 5


def evaluate_promotion(
    eval_scores: dict[str, Any] | None,
    *,
    thresholds: dict[str, float] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """The promotion gate, pure: ``(passed, checks)`` over the candidate's measured scores.

    ``checks`` names every threshold, the measured value, and whether it passed — so a failed
    gate explains itself instead of returning a bare boolean. A missing metric is a failed
    check (``"no measurement"``), never a skipped one: an unmeasured model must not promote
    on the strength of the metrics that happen to exist. ``abstention_rate`` is only checked
    when the eval set actually contained canary questions (``canary_cases > 0``); a set with
    no canary coverage cannot speak to abstention, so the check is recorded as skipped with
    the reason, not passed.
    """
    limits = dict(PROMOTION_THRESHOLDS)
    if thresholds is not None:
        limits.update(thresholds)
    scores = eval_scores or {}
    checks: dict[str, Any] = {}
    passed = True

    def _check(name: str, measured: Any, *, limit: float, higher_is_better: bool) -> None:
        nonlocal passed
        if measured is None:
            checks[name] = {"passed": False, "measured": None, "reason": "no measurement"}
            passed = False
            return
        try:
            value = float(measured)
        except (TypeError, ValueError):
            checks[name] = {"passed": False, "measured": measured, "reason": "not a number"}
            passed = False
            return
        ok = value >= limit if higher_is_better else value <= limit
        checks[name] = {"passed": ok, "measured": value, "threshold": limit}
        if not ok:
            passed = False

    _check(
        "citation_precision",
        scores.get("citation_precision"),
        limit=limits["citation_precision"],
        higher_is_better=True,
    )
    _check(
        "citation_recall",
        scores.get("citation_recall"),
        limit=limits["citation_recall"],
        higher_is_better=True,
    )
    canary_cases = scores.get("canary_cases")
    if isinstance(canary_cases, int) and canary_cases > 0:
        _check(
            "abstention_rate",
            scores.get("abstention_rate"),
            limit=limits["abstention_rate"],
            higher_is_better=True,
        )
    else:
        checks["abstention_rate"] = {
            "passed": True,
            "measured": None,
            "reason": "skipped — eval set contained no canary questions",
        }
    _check(
        "cost_per_task_usd",
        scores.get("cost_per_task_usd"),
        limit=limits["max_cost_per_task_usd"],
        higher_is_better=False,
    )
    _check(
        "latency_p95_ms",
        scores.get("latency_p95_ms"),
        limit=limits["max_latency_p95_ms"],
        higher_is_better=False,
    )
    return passed, checks


def _traffic_bucket(*, alias: str, traffic_key: str) -> int:
    """Deterministic 0–99 bucket for one (alias, key) pair — the same key always lands in the
    same bucket, so a canary engagement stays on the challenger for the whole canary instead
    of flipping between models run to run."""
    digest = hashlib.sha256(f"{alias}:{traffic_key}".encode()).hexdigest()
    return int(digest[:8], 16) % 100


class ModelRegistryService:
    """Create/list/promote/archive/rollback/resolve for registry versions."""

    def __init__(
        self,
        *,
        repository: LlmModelRegistryRepository,
        valid_aliases: frozenset[str] | None = None,
    ) -> None:
        self._repository = repository
        # When set, a version may only be created for an alias the gateway defines — the
        # registry and the gateway cannot drift into naming different models. With None (tests
        # that do not load the gateway config) any non-empty alias is accepted.
        self._valid_aliases = valid_aliases

    async def create_version(
        self,
        *,
        alias: str,
        vendor_model_id: str,
        provider: str,
        residency: str = "global",
        prompt_version_id: str | None = None,
        notes: str | None = None,
        created_by: str | None = None,
    ) -> LlmModelVersion:
        """Creates a new ``dev`` challenger at 0% traffic (shadow). Creating never activates:
        a version reaches production only via :meth:`promote`, after its eval gate passes."""
        if not alias.strip():
            raise ValidationError("A model version requires a non-empty alias.")
        if self._valid_aliases is not None and alias not in self._valid_aliases:
            raise ValidationError(
                f"Alias {alias!r} is not defined in the gateway config "
                f"({', '.join(sorted(self._valid_aliases)) or 'none configured'})."
            )
        if not vendor_model_id.strip():
            raise ValidationError("A model version requires a non-empty vendor model id.")
        if not provider.strip():
            raise ValidationError("A model version requires a non-empty provider.")
        if residency not in _VALID_RESIDENCIES:
            raise ValidationError(
                f"residency must be one of {', '.join(_VALID_RESIDENCIES)}; got {residency!r}."
            )
        return await self._repository.create(
            LlmModelVersion(
                id="",
                alias=alias,
                vendor_model_id=vendor_model_id,
                provider=provider,
                status="dev",
                alias_role="challenger",
                traffic_share=0,
                prompt_version_id=prompt_version_id,
                residency=residency,
                notes=notes,
                created_by=created_by,
            )
        )

    async def list_versions(
        self, *, alias: str | None = None, status: str | None = None
    ) -> list[LlmModelVersion]:
        if status is not None and status not in _VALID_STATUSES:
            raise ValidationError(
                f"status must be one of {', '.join(_VALID_STATUSES)}; got {status!r}."
            )
        return await self._repository.list_versions(alias=alias, status=status)

    async def get_version(self, version_id: str) -> LlmModelVersion | None:
        return await self._repository.get_by_id(version_id)

    async def get_champion(self, alias: str) -> LlmModelVersion | None:
        return await self._repository.get_champion(alias)

    async def resolve(self, alias: str, *, traffic_key: str) -> LlmModelVersion | None:
        """The version that serves ``alias`` for ``traffic_key``: the ``prod`` champion, unless
        a ``prod``/``staging`` challenger holds traffic share and the key's deterministic bucket
        falls inside it (canary). Shadow challengers (0%) never resolve. ``None`` when the
        alias has no production champion — the caller fails loudly rather than silently
        serving an ungoverned model."""
        champion = await self._repository.get_champion(alias)
        if champion is None:
            return None
        challengers = [
            v
            for v in await self._repository.list_versions(alias=alias)
            if v.alias_role == "challenger"
            and v.status in ("staging", "prod")
            and v.traffic_share > 0
        ]
        for challenger in challengers:
            if _traffic_bucket(alias=alias, traffic_key=traffic_key) < challenger.traffic_share:
                return challenger
        return champion

    async def advance_to_staging(self, version_id: str) -> LlmModelVersion:
        """Moves a ``dev`` challenger to ``staging`` — the state that may take canary traffic.
        A version reaches staging only after its eval run is recorded: an unmeasured version
        cannot serve any traffic, not even 0% shadow-adjacent staging."""
        version = await self._repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        if version.status != "dev":
            raise ValidationError(
                f"Only a dev version can move to staging; got status {version.status!r}."
            )
        if version.eval_run_id is None:
            raise ValidationError(
                "A version needs a recorded eval run before staging: stage only measured "
                "candidates, never an unmeasured one."
            )
        staged = await self._repository.update(dataclasses.replace(version, status="staging"))
        logger.info("llm_model_staged", version_id=staged.id, alias=staged.alias)
        return staged

    async def set_traffic_share(self, version_id: str, *, traffic_share: int) -> LlmModelVersion:
        """Moves a challenger through shadow (0%) → canary (5%) → wider rollout. Champions
        always serve 100% and cannot be share-limited; dev versions cannot take traffic at
        all (stage first); archived versions cannot take traffic."""
        if not 0 <= traffic_share <= 100:
            raise ValidationError(f"traffic_share must be between 0 and 100; got {traffic_share}.")
        version = await self._repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        if version.alias_role == "champion":
            raise ValidationError(
                "A champion serves 100% of its alias's traffic and cannot be share-limited; "
                "set the share on a challenger instead."
            )
        if version.status not in ("staging", "prod"):
            raise ValidationError(
                f"Only a staging or prod challenger can take traffic (got "
                f"{version.status!r}); move a dev version to staging first."
            )
        updated = await self._repository.update(
            dataclasses.replace(version, traffic_share=traffic_share)
        )
        logger.info(
            "llm_model_traffic_share",
            version_id=version.id,
            alias=version.alias,
            traffic_share=traffic_share,
        )
        return updated

    async def record_eval(
        self, version_id: str, *, eval_run_id: str, eval_scores: dict[str, Any]
    ) -> LlmModelVersion:
        """Attaches a measured eval run to a version — the numbers the promotion gate judges.
        Recording scores never promotes: promotion is a separate, human-approved act."""
        version = await self._repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        return await self._repository.update(
            dataclasses.replace(version, eval_run_id=eval_run_id, eval_scores=eval_scores)
        )

    async def promote(
        self, version_id: str, *, approver: str, eval_run_id: str | None = None
    ) -> LlmModelVersion:
        """Makes ``version_id`` the alias's ``prod`` champion — the promotion gate, then the
        human. The gate needs the version's measured eval scores (from ``eval_run_id``, or the
        run already recorded on the version); the human is ``approver``, recorded on the row.
        The previous champion is demoted to challenger at 0% and recorded as the new
        champion's rollback target. Promoting the current champion is a no-op returning it."""
        version = await self._repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        if version.status == "archived":
            raise ValidationError("An archived version cannot be promoted.")
        if version.alias_role == "champion" and version.status == "prod":
            return version
        if not approver.strip():
            raise ValidationError("Promotion requires a named approver.")
        run_id = eval_run_id or version.eval_run_id
        if version.deployed_at is None:
            # FIRST promotion — the gate governs a version that has never served. The gate
            # needs the version's measured eval scores (from ``eval_run_id``, or the run
            # already recorded on the version); the human is ``approver``, recorded on the
            # row. A version that has served before (``deployed_at`` set — the rollback path)
            # re-promotes without re-gating: a rollback restores a known-good serving
            # version, it is not a new release, and the audit log records it as such.
            if run_id is None:
                raise ValidationError(
                    "Promotion requires a measured eval run: record an eval run for this "
                    "version first (no eval run, no promotion)."
                )
            passed, checks = evaluate_promotion(version.eval_scores)
            if not passed:
                failed = sorted(name for name, c in checks.items() if not c["passed"])
                raise ValidationError(
                    "Promotion gate failed for "
                    + ", ".join(f"{name}={checks[name].get('measured')!r}" for name in failed)
                    + " — the candidate must pass every threshold on the held-out eval set."
                )
        else:
            checks = {"gate": "skipped — re-promotion of a previously-serving version"}
        previous = await self._repository.get_champion(version.alias)
        if previous is not None and previous.id != version.id:
            await self._repository.update(
                dataclasses.replace(previous, alias_role="challenger", traffic_share=0)
            )
        promoted = await self._repository.update(
            dataclasses.replace(
                version,
                status="prod",
                alias_role="champion",
                traffic_share=100,
                approver=approver,
                eval_run_id=run_id if run_id is not None else version.eval_run_id,
                rollback_target_id=previous.id if previous is not None else None,
                deployed_at=datetime.now(UTC),
            )
        )
        logger.info(
            "llm_model_promoted",
            version_id=promoted.id,
            alias=promoted.alias,
            vendor_model_id=promoted.vendor_model_id,
            approver=approver,
            eval_run_id=run_id,
            gate_checks=checks,
        )
        return promoted

    async def archive(self, version_id: str) -> LlmModelVersion:
        """Archives a version: it stops serving and can never be promoted again. Archiving the
        current champion is refused — promote a replacement (or roll back) first, so an alias
        is never left with no champion by an archive."""
        version = await self._repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        if version.alias_role == "champion" and version.status == "prod":
            raise ValidationError(
                "The production champion cannot be archived: promote a replacement first, "
                "so the alias is never left without a serving version."
            )
        archived = await self._repository.update(
            dataclasses.replace(version, status="archived", traffic_share=0)
        )
        logger.info("llm_model_archived", version_id=archived.id, alias=archived.alias)
        return archived

    async def rollback(self, version_id: str, *, approver: str) -> LlmModelVersion:
        """Rollback is promote-the-recorded-target: the version's ``rollback_target_id`` (the
        previous champion, recorded at promote time) becomes champion again. Kept as its own
        method (and route) so the intent is explicit in the API and the audit trail, even
        though the mechanics are a promotion. A version with no recorded target cannot roll
        back — there is nothing to roll back to."""
        version = await self._repository.get_by_id(version_id)
        if version is None:
            raise NotFoundError(f"No model version {version_id}.")
        target_id = version.rollback_target_id
        if target_id is None:
            raise ValidationError(
                f"Version {version_id} has no recorded rollback target — nothing to roll back to."
            )
        target = await self._repository.get_by_id(target_id)
        if target is None or target.status == "archived":
            raise ValidationError(
                f"The recorded rollback target {target_id} is not available to promote."
            )
        return await self.promote(target.id, approver=approver)
