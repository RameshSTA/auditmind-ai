"""HTTP adapter for the RAG tool ports (:class:`ApiSearchClient`, :class:`FindingWriter`) —
closes the named gap: nodes previously built prompts from the raw task string only, and no tool
call ever wrote an agent's draft back into apps/api's reporting context.

Forwards the *same bearer token* the caller's own request to this service already carried
(``shared/auth.get_bearer_token``) — this adapter mints nothing, holds no service credential of
its own. apps/api validates that token exactly as it would for any other caller, and its own
RLS/engagement-membership checks are what actually enforce access; this class is a thin transport,
not a second authorization layer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from agent_orchestrator.domain.entities import RetrievedChunk
from agent_orchestrator.shared.errors import UpstreamApiError
from agent_orchestrator.shared.logging import get_logger

logger = get_logger(__name__)

# BGE-M3 (retrieval's embedding model, apps/api) is CPU-bound in this environment — encoding even
# one short query took ~35s in practice (confirmed against the real service, not assumed), well
# past a typical API timeout. This client waits long enough for that real latency rather than
# timing out a call that was actually going to succeed; the finding-write calls below are ordinary
# fast Postgres writes and don't need nearly this much headroom, but share the same budget for
# simplicity since a slow search is the dominant real-world case this client has to tolerate.
_TIMEOUT_SECONDS = 60.0

# Read-only search is safe to repeat, but only *fast* failures are retried: a connection that
# never opened, or a gateway error (502/503/504). A read timeout is not retried, because the slow
# search may well be still running and a retry would triple the wait.
_RETRY_ATTEMPTS = 3
_RETRY_BASE_DELAY_SECONDS = 0.5
_RETRYABLE_STATUS = frozenset({502, 503, 504})
_RETRYABLE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError)


class _TransientUpstreamError(Exception):
    """A fast, retryable failure from apps/api (internal to this module)."""


class HttpApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        bearer_token: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"authorization": f"Bearer {bearer_token}"}
        self._sleep = sleep

    async def hybrid_search(
        self, *, engagement_id: str, query: str, limit: int = 5
    ) -> list[RetrievedChunk]:
        """The fused hybrid search (``GET .../search/hybrid``) — one call runs apps/api's
        keyword leg and semantic leg and combines them with reciprocal rank fusion, so the
        agent always searches both ways at once. This replaced the old semantic-only call:
        the tool was already named ``hybrid_search`` in the registry while the port quietly
        called only the vector leg, so a keyword-only match (an exact invoice number, a
        vendor name spelled one way) could be missed entirely."""
        url = f"{self._base_url}/v1/engagements/{engagement_id}/search/hybrid"
        try:
            response = await self._get_with_retry(url, params={"q": query, "limit": limit})
        except (httpx.HTTPError, _TransientUpstreamError) as exc:
            logger.warning("rag_search_failed", engagement_id=engagement_id, error=str(exc))
            raise UpstreamApiError(
                "Could not reach apps/api's hybrid search endpoint for real evidence."
            ) from exc

        return [
            RetrievedChunk(
                chunk_id=row["chunk_id"],
                document_id=row["document_id"],
                text=row["text"],
                rank=row["rank"],
                keyword_rank=row.get("keyword_rank"),
                semantic_rank=row.get("semantic_rank"),
                fused_score=row.get("fused_score"),
            )
            for row in response.json()
        ]

    async def _get_with_retry(self, url: str, *, params: dict[str, Any]) -> httpx.Response:
        """GET with up to ``_RETRY_ATTEMPTS`` tries on fast transient failures (see above)."""
        for attempt in range(1, _RETRY_ATTEMPTS + 1):
            try:
                async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                    response = await client.get(url, params=params, headers=self._headers)
                if response.status_code in _RETRYABLE_STATUS:
                    raise _TransientUpstreamError(f"HTTP {response.status_code}")
                response.raise_for_status()
                return response
            except (_TransientUpstreamError, *_RETRYABLE_ERRORS):
                if attempt == _RETRY_ATTEMPTS:
                    raise
                await self._sleep(_RETRY_BASE_DELAY_SECONDS * 2 ** (attempt - 1))
        raise AssertionError("unreachable")  # pragma: no cover

    async def submit_finding_draft(
        self,
        *,
        engagement_id: str,
        title: str,
        description: str,
        severity: str,
        evidence: list[RetrievedChunk],
        ai_model: str | None = None,
        ai_cost_usd: float | None = None,
        ai_fallback_used: bool = False,
    ) -> str:
        """Posts the draft to apps/api, carrying the Wave 1 cost attribution: the serving
        model alias, that call's priced cost, and whether a fallback served it. The API
        stores them on the finding so the UI can show cost next to the finding's model."""
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                finding_response = await client.post(
                    f"{self._base_url}/v1/engagements/{engagement_id}/findings",
                    json={
                        "title": title,
                        "description": description,
                        "severity": severity,
                        "ai_model_alias": ai_model,
                        "ai_cost_usd": ai_cost_usd,
                        "ai_fallback_used": ai_fallback_used,
                    },
                    headers=self._headers,
                )
                finding_response.raise_for_status()
                finding_id = str(finding_response.json()["id"])

                for chunk in evidence:
                    # A quoted snippet, not the chunk id alone — AttachEvidenceRequest.citation_text
                    # is what a reviewer reads on the Findings panel to judge the citation without
                    # opening the source document; the id alone would tell them nothing.
                    snippet = chunk.text[:280]
                    evidence_response = await client.post(
                        f"{self._base_url}/v1/engagements/{engagement_id}/findings/"
                        f"{finding_id}/evidence",
                        json={"chunk_id": chunk.chunk_id, "citation_text": snippet},
                        headers=self._headers,
                    )
                    evidence_response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("rag_finding_write_failed", engagement_id=engagement_id, error=str(exc))
            raise UpstreamApiError(
                "Could not write this run's draft finding back to apps/api."
            ) from exc

        return finding_id

    async def record_agent_run_completed(
        self, *, engagement_id: str, run_id: str, use_case: str, status: str
    ) -> None:
        """Reports one run's terminal outcome into apps/api's audit trail
        (``POST .../audit-events/agent-run`` → ``agent.run_completed``).
        Best-effort from the caller's side — a failure raises
        :class:`UpstreamApiError` and the orchestrator swallows it (logged),
        so a trail-write failure never fails the run itself. The endpoint
        only accepts terminal statuses, so the caller must not invoke this
        for a run still awaiting human review."""
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    f"{self._base_url}/v1/engagements/{engagement_id}/audit-events/agent-run",
                    json={"run_id": run_id, "use_case": use_case, "status": status},
                    headers=self._headers,
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning(
                "agent_run_audit_bridge_failed",
                engagement_id=engagement_id,
                run_id=run_id,
                error=str(exc),
            )
            raise UpstreamApiError(
                "Could not record this run's completion in apps/api's audit trail."
            ) from exc

    async def get_standing_eval(self, *, engagement_id: str) -> dict[str, Any]:
        """The rule-engine standing evaluation (``GET .../risk/standing-eval``)
        — per-rule precision/recall over the labelled sample set, embedded
        verbatim in the standing eval run's aggregate."""
        url = f"{self._base_url}/v1/engagements/{engagement_id}/risk/standing-eval"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                response = await client.get(url, headers=self._headers)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("standing_eval_read_failed", engagement_id=engagement_id, error=str(exc))
            raise UpstreamApiError("Could not read apps/api's standing evaluation.") from exc
        result: dict[str, Any] = response.json()
        return result

    async def list_anomalies(self, *, engagement_id: str) -> list[dict[str, object]]:
        return await self._get_json(f"/v1/engagements/{engagement_id}/anomalies")

    async def list_risk_scores(self, *, engagement_id: str) -> list[dict[str, object]]:
        return await self._get_json(f"/v1/engagements/{engagement_id}/risk-scores")

    async def list_vendors(self, *, engagement_id: str) -> list[dict[str, object]]:
        return await self._get_json(f"/v1/engagements/{engagement_id}/knowledge-graph/vendors")

    # --- SQL specialist (application/nodes.py's sql node) ---
    # apps/api's parameterised-query-template surface (Phase 3): the SQL agent lists
    # the templates, picks one, and runs it with bound parameters — it never
    # authors SQL, and no free-text SQL crosses this boundary in either direction.

    async def list_query_templates(self, *, engagement_id: str) -> list[dict[str, object]]:
        return await self._get_json(f"/v1/engagements/{engagement_id}/query/templates")

    async def run_sql_template(
        self, *, engagement_id: str, template_key: str, params: dict[str, object]
    ) -> dict[str, object]:
        result: dict[str, object] = await self._post_json(
            f"/v1/engagements/{engagement_id}/query/run",
            json={"template_key": template_key, "params": params},
        )
        return result

    # --- Ray direct actions (application/ray_chat_service.py's action dispatcher) ---
    # Each wraps exactly one confirmed, synchronous apps/api endpoint the real UI pages already
    # call — same auth model (the caller's own bearer token), same request/response shapes, no new
    # endpoint invented on the apps/api side for any of these.

    async def import_transactions(
        self, *, engagement_id: str, transactions: list[dict[str, object]]
    ) -> list[dict[str, object]]:
        result: list[dict[str, object]] = await self._post_json(
            f"/v1/engagements/{engagement_id}/transactions",
            json={"transactions": transactions},
        )
        return result

    async def run_risk_scan(self, *, engagement_id: str) -> list[dict[str, object]]:
        result: list[dict[str, object]] = await self._post_json(
            f"/v1/engagements/{engagement_id}/risk/scan", json={}
        )
        return result

    async def compute_risk_scores(self, *, engagement_id: str) -> list[dict[str, object]]:
        result: list[dict[str, object]] = await self._post_json(
            f"/v1/engagements/{engagement_id}/risk/score", json=None
        )
        return result

    async def resolve_vendors(self, *, engagement_id: str) -> dict[str, object]:
        result = await self._post_json(
            f"/v1/engagements/{engagement_id}/knowledge-graph/resolve", json=None
        )
        return result if isinstance(result, dict) else {}

    async def generate_report(self, *, engagement_id: str) -> dict[str, object]:
        result = await self._post_json(f"/v1/engagements/{engagement_id}/reports", json=None)
        return result if isinstance(result, dict) else {}

    async def generate_embeddings(
        self, *, engagement_id: str, document_id: str
    ) -> dict[str, object]:
        result = await self._post_json(
            f"/v1/engagements/{engagement_id}/documents/{document_id}/embeddings", json=None
        )
        return result if isinstance(result, dict) else {}

    async def _get_json(self, path: str) -> list[dict[str, object]]:
        url = f"{self._base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                response = await client.get(url, headers=self._headers)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("rag_context_read_failed", path=path, error=str(exc))
            raise UpstreamApiError(f"Could not read context from apps/api ({path}).") from exc
        result: list[dict[str, object]] = response.json()
        return result

    async def _post_json(self, path: str, *, json: object) -> Any:
        url = f"{self._base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                response = await client.post(url, json=json, headers=self._headers)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("ray_action_call_failed", path=path, error=str(exc))
            raise UpstreamApiError(
                f"Could not complete this action against apps/api ({path})."
            ) from exc
        return response.json()
