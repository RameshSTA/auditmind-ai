"""The nine agent nodes, as dependency-injected graph node functions.

Each node is an ``async`` method on :class:`AgentNodes`, which is constructed with an
:class:`~agent_orchestrator.domain.ports.LlmClient`. A node returns a *partial* ``AgentState`` — the
subset of channels it writes — which LangGraph merges into the run state using each channel's
reducer. Returning a partial (not mutating the input) is what keeps the append-reducer channels
parallel-safe: two specialists running concurrently each return their own channel's delta, and
LangGraph merges both without either seeing the other's write.

Nodes split into LLM-driven and deterministic, with one deliberate upgrade: Evaluation moved from
the deterministic column to the LLM-driven one.

    * LLM-driven (Planner, Retrieval, SQL, Knowledge Graph, Fraud Detection, Evaluation, Report
      Generation) call ``self._llm.complete(...)`` — a real gateway call in production, a fake in
      tests. This is a *real integration* against the ``LlmClient`` port, never a stub: the node
      builds a genuine prompt from state and consumes a genuine :class:`ModelResponse`.
    * deterministic (Context Engineering, Guardrail) do real in-state work with no model call at
      all — these must not be LLM guesses (the fraud *score* is computed deterministically
      upstream; context budgeting and injection/PII scanning are algorithmic). Evaluation *used*
      to be a deterministic evidence-presence proxy; it now makes a genuine second, independent
      model call asking whether the gathered narrative actually answers the task, not just
      whether text exists — see ``evaluation()``'s own docstring below.

Retrieval, Fraud Detection, and Knowledge Graph now call their real tools
(``hybrid_search``/``get_anomaly_cluster``/``get_risk_score``/``graph_traverse``) against
``apps/api`` for real — the named RAG gap this class used to have. Each specialist builds its
prompt from the task *and* whatever real evidence its tool call returned, and the output guardrail
(``guardrail_out``) writes a clean, evidence-backed draft back into ``apps/api``'s reporting
context via ``submit_finding_draft`` — the write half of the loop. The SQL agent joined them in
Phase 3: ``run_sql_template`` now calls apps/api's parameterised-query-template surface
(``POST .../query/run``), so the SQL specialist picks a template, binds parameters, and drafts
from the real rows it got back — it still never authors SQL itself. The Planner
now also decomposes into a genuine multi-step plan (which of the four evidence specialists a task
actually needs), not a single hardcoded retrieval step — ``routing.specialists_for_plan`` already
supported dispatching every specialist named across a multi-step plan; only the parser was missing.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any

from agent_orchestrator.application.citation_verifier import verify_citations
from agent_orchestrator.application.retrieval_planning import decompose_task, fuse_chunk_lists
from agent_orchestrator.domain.agents import AgentRole
from agent_orchestrator.domain.entities import ModelResponse, PromptMessage, RetrievedChunk
from agent_orchestrator.domain.ports import LlmClient, PromptResolver, RagApiClient
from agent_orchestrator.domain.reasoning import ThinkingEffort
from agent_orchestrator.domain.state import AgentState, PlanStep
from agent_orchestrator.shared.errors import UpstreamApiError
from agent_orchestrator.shared.logging import get_logger

if TYPE_CHECKING:
    from agent_orchestrator.application.hooks import HookRunner
    from agent_orchestrator.application.reasoning_service import ReasoningService

logger = get_logger(__name__)

# The four evidence specialists a plan may dispatch to — the Planner's structured decomposition
# is validated against exactly this set, matching `domain.agents.EVIDENCE_SPECIALISTS` (kept as
# plain strings here since that's the JSON-parseable shape the model's response takes).
_PLANNABLE_AGENTS = (
    AgentRole.RETRIEVAL.value,
    AgentRole.SQL.value,
    AgentRole.KNOWLEDGE_GRAPH.value,
    AgentRole.FRAUD_DETECTION.value,
)

_PLANNER_PROMPT = (
    "Task: {task}\n\n"
    "Which specialists does this task need? Choose one or more from: "
    "retrieval, sql, knowledge_graph, fraud_detection.\n"
    "- retrieval: finds evidence passages in uploaded documents.\n"
    "- sql: queries structured transaction data via a parameterized template.\n"
    "- knowledge_graph: traces vendor/payment relationships.\n"
    "- fraud_detection: reads pre-computed anomaly and risk scores.\n"
    "Respond with ONLY a JSON array of the agent names you chose, e.g. "
    '["retrieval", "fraud_detection"]. If unsure, include "retrieval" — it is the most broadly '
    "useful default for an evidence-gathering task."
)

_EVALUATION_SYSTEM_PROMPT = (
    "You are a strict evaluator for an internal-audit AI. Given a task and a gathered narrative, "
    "judge whether the narrative directly and specifically answers the task using only what is "
    "actually stated in it — never reward speculation or generic language. Respond with ONLY a "
    "number from 0.0 to 1.0: 1.0 means fully and specifically supported, 0.0 means unrelated, "
    "vague, or unsupported."
)

# A minimal, reviewed system framing per agent. These are the *fallback* prompts: the
# versioned store (``application/prompt_service.py``) is the governance home for role prompts,
# and a node uses the store's active version whenever one exists — these inline strings are
# what a node falls back to when no store is configured or no version is stored yet, so
# behaviour is unchanged until a version is first promoted.
_SYSTEM_FRAMING: dict[AgentRole, str] = {
    AgentRole.PLANNER: (
        "You are the Planner for an internal-audit AI. Decompose the task into sub-tasks, assign "
        "each to a specialist agent, and record their dependency order. Never gather evidence "
        "yourself."
    ),
    AgentRole.RETRIEVAL: (
        "You are the Retrieval Agent. Answer only from the provided passages. If no passage "
        "supports an answer, say so explicitly — never answer from prior knowledge."
    ),
    AgentRole.SQL: (
        "You are the SQL Agent. Select a parameterized query template and bind its parameters. "
        "Never author raw SQL. Respond with ONLY a JSON object: "
        '{"template_key": "<one of the listed templates>", "params": {}}. '
        "Omit parameters the template does not declare; use a template's default when unsure."
    ),
    AgentRole.KNOWLEDGE_GRAPH: (
        "You are the Knowledge Graph Agent. Answer relationship questions from graph facts using "
        "a parameterized traversal template."
    ),
    AgentRole.FRAUD_DETECTION: (
        "You are the Fraud Detection Agent. Triage and explain pre-computed anomaly signals — you "
        "never compute a fraud score yourself."
    ),
    AgentRole.REPORT_GENERATION: (
        "You are the Report Generation Agent. Compile only already-confirmed findings and their "
        "citation chains into a structured report."
    ),
}

# The exact hardcoded system prompt per role a node falls back to when the versioned prompt
# store has no active version for that role — the same strings as ``_SYSTEM_FRAMING`` plus the
# Evaluation judge prompt (which lives outside ``_SYSTEM_FRAMING`` because it is a judge
# instruction, not an agent framing). Roles with no reasoning prompt of their own (Guardrail,
# Context Engineering, Ray Actions) have no entry here: ``get_active`` returns ``None``
# for them and no node asks for one.
_DEFAULT_ROLE_PROMPTS: dict[AgentRole, str] = {
    **_SYSTEM_FRAMING,
    AgentRole.EVALUATION: _EVALUATION_SYSTEM_PROMPT,
}


def default_role_prompts() -> dict[AgentRole, str]:
    """A copy of the hardcoded fallback system prompt per role — the version-1 content
    ``PromptService.get_active`` returns in-memory when no stored version exists yet."""
    return dict(_DEFAULT_ROLE_PROMPTS)


class AgentNodes:
    """The graph's nine nodes, sharing one injected :class:`LlmClient`.

    A class rather than nine free functions so the ``LlmClient`` is injected once and every
    LLM-driven node shares it — and so a test constructs ``AgentNodes(fake_llm_client)`` and gets
    the whole graph's node behavior against the fake, no globals, the same DI discipline
    ``apps/api``'s services use.
    """

    def __init__(
        self,
        llm_client: LlmClient,
        api_client: RagApiClient,
        *,
        default_model: str,
        prompt_resolver: PromptResolver | None = None,
        top_k: int = 5,
        temperature: float | None = None,
        task_models: dict[str, str] | None = None,
        residency: str | None = None,
        prices_per_million: dict[str, tuple[float, float]] | None = None,
        constitution_preamble: str | None = None,
        hook_runner: HookRunner | None = None,
        reasoning_service: ReasoningService | None = None,
    ) -> None:
        self._llm = llm_client
        self._api = api_client
        self._model = default_model
        # Per-task models (Wave 1): which alias each node calls — planner runs the
        # orchestration model, retrieval/SQL/KG run the RAG model, fraud detection the
        # classification model, evaluation the adjudication model, report generation the
        # report model. ``None`` (the default, and what every existing test constructs)
        # means every node runs the default model, exactly as before. ``residency`` is
        # forwarded to every call (``"au-only"`` forces the gateway's AU-only router).
        self._task_models = task_models or {}
        self._residency = residency
        # Wave 1 cost attribution: the gateway prices (INDEX figures from the config) the
        # finding's cost is priced from, and the latest model response in this run — the
        # call the finding is attributed to. ``None`` prices means the cost is unknown.
        self._prices_per_million = prices_per_million
        self._last_response: ModelResponse | None = None
        # Per-engagement AI config (Wave 2, item 6): the retrieval depth every
        # hybrid search in the run uses, and the sampling temperature every
        # model call in the run uses (``None`` = the provider default — the
        # config's 0.0 default is passed explicitly by the orchestrator, so a
        # run on defaults is deterministic). Both default to the pre-config
        # behaviour, so existing callers constructing nodes without them are
        # unaffected.
        self._top_k = top_k
        self._temperature = temperature
        # Optional: when set, each node's system prompt is resolved from the versioned prompt
        # store (``application/prompt_service.py``) instead of the hardcoded fallback. ``None``
        # (the default, and what every existing test constructs) keeps the old behaviour exactly.
        self._prompt_resolver = prompt_resolver
        # Wave 5 — the Audit Constitution, enforced in the system prompt: when set, the
        # active constitution text is prepended to every node's system prompt (stored or
        # fallback). ``None`` means no constitution is enforced on this run.
        self._constitution_preamble = constitution_preamble
        # Wave 5 — deterministic hooks and reasoning traces. ``None`` (the default) keeps
        # the old behaviour exactly: the draft is submitted without a hook gate and no
        # trace is recorded. When wired, ``guardrail_out`` runs the pre-write hooks
        # (PII scan, citation check, no-posting rule, constitution check) before any
        # write, and records a summarised reasoning trace with the submitted finding.
        self._hook_runner = hook_runner
        self._reasoning_service = reasoning_service

    async def _complete(self, *, messages: list[PromptMessage], model: str) -> ModelResponse:
        """One node model call: forwards to the injected client and remembers the response —
        the call a finding submitted by ``guardrail_out`` is attributed to. Every LLM-driven
        node goes through here, so the attribution is the run's last model call before
        submission, whatever the graph path was."""
        response = await self._llm.complete(
            messages=messages,
            model=model,
            max_tokens=1024,
            temperature=self._temperature,
            residency=self._residency,
        )
        self._last_response = response
        return response

    def _drafting_cost_usd(self) -> float | None:
        """The priced cost of the last model call before submission, or ``None`` when no
        call has happened yet or the serving model is unpriced (unknown, never 0.0)."""
        response = self._last_response
        if response is None or self._prices_per_million is None:
            return None
        prices = self._prices_per_million.get(response.model)
        if prices is None:
            return None
        input_price, output_price = prices
        return (
            response.input_tokens * input_price + response.output_tokens * output_price
        ) / 1_000_000

    def _model_for(self, task: str) -> str:
        """The alias the node for ``task`` calls — the per-task choice when set, else the
        run's default model."""
        return self._task_models.get(task, self._model)

    async def _system_prompt(self, role: AgentRole) -> tuple[str, str]:
        """The system prompt for ``role`` plus the version label that produced it:
        the store's active version when a resolver is configured and a version
        exists, else the exact hardcoded fallback string with the
        ``"default-<role>"`` sentinel label. The label is what each node records
        into the run's ``prompt_versions`` channel, so a reviewer can see exactly
        which prompt version every step of a run actually ran on. A resolver
        that raises is not swallowed here — a prompt-store outage should fail the
        run loudly rather than silently run on a stale fallback a reviewer
        believes is governed.

        Wave 5: when a constitution preamble is set, it is prepended to the
        resolved prompt (stored or fallback) — the constitution is enforced
        in the system prompt, not just documented next to it.
        """
        if self._prompt_resolver is not None:
            version = await self._prompt_resolver.get_active(role)
            if version is not None:
                return self._with_constitution(version.content), version.id
        return (
            self._with_constitution(_DEFAULT_ROLE_PROMPTS[role]),
            f"default-{role.value}",
        )

    def _with_constitution(self, prompt: str) -> str:
        """Prepends the active constitution text to a system prompt, or
        returns the prompt unchanged when no constitution is wired."""
        if self._constitution_preamble is None:
            return prompt
        return (
            "# Audit Constitution (enforced — these principles govern this run)\n"
            f"{self._constitution_preamble}\n\n---\n\n{prompt}"
        )

    # --- 01 Planner (LLM-driven, orchestration root) ---
    async def planner(self, state: AgentState) -> AgentState:
        """Decompose the task into a plan.

        Increments ``retry_count`` only on a re-plan (when a plan already exists in state) so the
        first plan does not consume the re-plan budget — the increment reducer adds the ``1`` this
        returns to the running total.
        """
        is_replan = bool(state.get("plan"))
        system_prompt, prompt_version = await self._system_prompt(AgentRole.PLANNER)
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(role="user", content=_PLANNER_PROMPT.format(task=state["task"])),
            ],
            model=self._model_for("orchestration"),
        )
        # Real multi-step decomposition: the model picks which of the four evidence specialists
        # this task needs (it may pick more than one — e.g. a vendor-concentration question needs
        # both Retrieval and Knowledge Graph). `routing.specialists_for_plan` already fully
        # supports dispatching every distinct specialist named across the plan's steps in one
        # parallel superstep — this was previously the *only* piece missing, always handed a
        # single hardcoded retrieval step regardless of what the model said.
        agents = _parse_plan_agents(response.text)
        plan: list[PlanStep] = [
            {
                "step_id": f"s{i + 1}",
                "agent": agent,
                "objective": state["task"],
                "depends_on": [],
            }
            for i, agent in enumerate(agents)
        ]
        result: AgentState = {
            "plan": plan,
            "prompt_versions": {AgentRole.PLANNER.value: prompt_version},
        }
        if is_replan:
            result["retry_count"] = 1
        return result

    # --- 02 Retrieval (LLM-driven synthesis over real, tool-fetched passages) ---
    async def retrieval(self, state: AgentState) -> AgentState:
        """Calls the ``hybrid_search`` tool (apps/api's RRF-fused hybrid search) for real
        passages, then asks the model to answer only from what it got back. ``chunks`` on the
        returned draft carries each passage's real chunk/document id — this is what
        ``guardrail_out`` reads to cite real evidence when it writes the draft finding, and
        what makes the model's ``[chunk:<id>]`` citations checkable against an actual row
        instead of invented.

        Hard rule — no chunk, no answer: when the search returns nothing, no model
        call is made at all and the draft says so honestly, so an answer can never
        be synthesised from prior knowledge and presented as evidence-backed.
        When passages exist, the model's draft passes through the post-generation
        citation verifier (``application/citation_verifier.py``): sentences whose
        citations do not support them are dropped, and the verdict is recorded
        on the draft for the reviewer to see.
        """
        queries = decompose_task(state["task"]) or [state["task"]]
        if len(queries) == 1:
            chunks = await self._api.hybrid_search(
                engagement_id=state["engagement_id"], query=queries[0], limit=self._top_k
            )
        else:
            per_query = await asyncio.gather(
                *(
                    self._api.hybrid_search(
                        engagement_id=state["engagement_id"], query=q, limit=self._top_k
                    )
                    for q in queries
                )
            )
            chunks = fuse_chunk_lists(per_query, self._top_k)
        if not chunks:
            draft: dict[str, Any] = {
                "agent": AgentRole.RETRIEVAL.value,
                "draft": (
                    "No passages were found for this task in the engagement's "
                    "documents, so no answer can be given from the evidence."
                ),
                "chunks": [],
                "citation_verdict": {
                    "supported": 0,
                    "unsupported": 0,
                    "uncited": 0,
                    "citation_accuracy": 1.0,
                    "sentences": [],
                    "reason": "no_evidence_no_answer",
                },
            }
            return {"evidence_retrieval": [draft]}
        passages = "\n\n".join(f"[chunk:{c.chunk_id}] {c.text}" for c in chunks)
        system_prompt, prompt_version = await self._system_prompt(AgentRole.RETRIEVAL)
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(
                    role="user", content=f"Task: {state['task']}\n\nPassages:\n{passages}"
                ),
            ],
            model=self._model_for("rag"),
        )
        verification = verify_citations(response.text, chunks)
        draft = {
            "agent": AgentRole.RETRIEVAL.value,
            "draft": verification.cleaned_answer,
            "chunks": [
                {
                    "chunk_id": c.chunk_id,
                    "document_id": c.document_id,
                    "text": c.text,
                    "rank": c.rank,
                }
                for c in chunks
            ],
            "citation_verdict": verification.to_dict(),
        }
        return {
            "evidence_retrieval": [draft],
            "prompt_versions": {AgentRole.RETRIEVAL.value: prompt_version},
        }

    # --- 03 SQL (LLM-driven template selection over real rows) ---
    async def sql(self, state: AgentState) -> AgentState:
        """Calls the ``run_sql_template`` tool — apps/api's parameterised-query-template
        surface (``POST .../query/run``). The model picks a template and binds its
        parameters (JSON); the node validates the choice against the template list
        the API itself returned, runs it, and asks the model to draft only from the
        rows it got back. A selection the model cannot express as valid JSON, or a
        template key the API did not list, produces an honest draft saying so —
        never a guessed template or invented rows."""
        templates = await self._api.list_query_templates(engagement_id=state["engagement_id"])
        if not templates:
            return {
                "sql_results": [
                    {
                        "agent": AgentRole.SQL.value,
                        "draft": (
                            "No query templates are available for this engagement, "
                            "so no structured data could be gathered."
                        ),
                    }
                ]
            }
        template_list = "\n".join(
            f"- {t.get('key')}: {t.get('name')} — {t.get('description')}" for t in templates
        )
        system_prompt, prompt_version = await self._system_prompt(AgentRole.SQL)
        selection_response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(
                    role="user",
                    content=(f"Task: {state['task']}\n\nAvailable templates:\n{template_list}"),
                ),
            ],
            model=self._model_for("rag"),
        )
        try:
            selection = json.loads(selection_response.text)
            template_key = selection["template_key"]
            params = selection.get("params") or {}
            if not isinstance(template_key, str) or not isinstance(params, dict):
                raise ValueError("selection is not a template key plus params object")
        except (ValueError, KeyError, TypeError, AttributeError):
            return {
                "sql_results": [
                    {
                        "agent": AgentRole.SQL.value,
                        "draft": (
                            "The SQL agent could not select a query template for "
                            "this task, so no structured data was gathered."
                        ),
                    }
                ]
            }
        if template_key not in {str(t.get("key")) for t in templates}:
            return {
                "sql_results": [
                    {
                        "agent": AgentRole.SQL.value,
                        "draft": (
                            f"The SQL agent selected template {template_key!r}, which "
                            "is not one of the available templates, so no structured "
                            "data was gathered."
                        ),
                    }
                ]
            }
        result = await self._api.run_sql_template(
            engagement_id=state["engagement_id"],
            template_key=template_key,
            params={str(k): v for k, v in params.items()},
        )
        rows = result.get("rows", [])
        rows_text = json.dumps(rows, default=str)[:4000] if rows else "No rows returned."
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(
                    role="user",
                    content=(
                        f"Task: {state['task']}\n\nTemplate: {template_key}\n\n"
                        f"Rows:\n{rows_text}\n\n"
                        "Summarize what these rows show for the task, citing the "
                        "template. If no rows were returned, say so explicitly."
                    ),
                ),
            ],
            model=self._model_for("rag"),
        )
        draft = {
            "agent": AgentRole.SQL.value,
            "draft": response.text,
            "template_key": template_key,
            "rows": rows,
            "row_count": result.get("row_count", len(rows) if isinstance(rows, list) else 0),
        }
        return {
            "sql_results": [draft],
            "prompt_versions": {AgentRole.SQL.value: prompt_version},
        }

    # --- 04 Knowledge Graph (LLM-driven synthesis over real vendor data) ---
    async def knowledge_graph(self, state: AgentState) -> AgentState:
        """Calls the ``graph_traverse`` tool — apps/api's resolved-vendor read model — so the
        model reasons over real vendor/transaction aggregates for this engagement, not a guess."""
        vendors = await self._api.list_vendors(engagement_id=state["engagement_id"])
        context = (
            f"Resolved vendors: {vendors}"
            if vendors
            else "No vendors have been resolved into the knowledge graph for this engagement yet."
        )
        system_prompt, prompt_version = await self._system_prompt(AgentRole.KNOWLEDGE_GRAPH)
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(role="user", content=f"Task: {state['task']}\n\n{context}"),
            ],
            model=self._model_for("rag"),
        )
        draft = {"agent": AgentRole.KNOWLEDGE_GRAPH.value, "draft": response.text}
        return {
            "graph_context": [draft],
            "prompt_versions": {AgentRole.KNOWLEDGE_GRAPH.value: prompt_version},
        }

    # --- 05 Fraud Detection (LLM triage over real pre-computed signals) ---
    async def fraud_detection(self, state: AgentState) -> AgentState:
        """Calls the ``get_anomaly_cluster``/``get_risk_score`` tools — apps/api's already
        rule-engine- and ML-computed anomalies/risk scores — so triage narrates real signals; the
        fraud *score* itself is still computed deterministically upstream (never by this LLM)."""
        anomalies = await self._api.list_anomalies(engagement_id=state["engagement_id"])
        risk_scores = await self._api.list_risk_scores(engagement_id=state["engagement_id"])
        context = (
            f"Open anomalies: {anomalies}\n\nComputed risk scores: {risk_scores}"
            if anomalies or risk_scores
            else "No anomalies or risk scores have been computed for this engagement yet."
        )
        system_prompt, prompt_version = await self._system_prompt(AgentRole.FRAUD_DETECTION)
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(role="user", content=f"Task: {state['task']}\n\n{context}"),
            ],
            model=self._model_for("classification"),
        )
        return {
            "fraud_signals": {"narrative": response.text},
            "prompt_versions": {AgentRole.FRAUD_DETECTION.value: prompt_version},
        }

    # --- 07 Context Engineering (DETERMINISTIC) ---
    async def context_engineering(self, state: AgentState) -> AgentState:
        """Deduplicate, rank, and budget the gathered evidence. No model call.

        Concatenates the drafts from every evidence channel into one engineered context string,
        deduplicating identical drafts — a real, deterministic operation over in-state evidence:
        this stage is 'the one place that decides what a model actually sees', not itself a model
        guess. Token-budget truncation is a simple character cap here; the real token-aware
        budgeter is deferred along with the tokenizer choice.
        """
        drafts: list[str] = []
        seen: set[str] = set()
        # Three literal `.get()` calls, not a loop over dynamic channel-name strings: TypedDict
        # attribute access needs a literal key for mypy to know each channel's declared value
        # type (`list[dict[str, Any]]`) rather than widening to `object`.
        evidence_channels = (
            state.get("evidence_retrieval", []),
            state.get("sql_results", []),
            state.get("graph_context", []),
        )
        for channel_items in evidence_channels:
            for item in channel_items:
                draft = str(item.get("draft", ""))
                if draft and draft not in seen:
                    seen.add(draft)
                    drafts.append(draft)
        fraud = state.get("fraud_signals", {}).get("narrative")
        if fraud and fraud not in seen:
            drafts.append(fraud)
        return {"engineered_context": "\n\n".join(drafts)}

    # --- 08 Evaluation (DETERMINISTIC groundedness proxy) ---
    async def evaluation(self, state: AgentState) -> AgentState:
        """Score the engineered context's groundedness with a real LLM-judge call — the deferred
        replacement named in this class's own prior scaffold comment.

        An empty ``engineered_context`` scores 0.0 without spending a model call on it (there is
        nothing to judge — no evidence was gathered at all). Otherwise a second, independent model
        call is asked whether the gathered narrative actually, specifically answers the task —
        not merely whether *some* text exists, the real judgment DeepEval/Ragas-style groundedness
        scoring performs (still the eventual upgrade over a single judge call, but a genuine second
        opinion rather than a hardcoded proxy). Fails closed: a judge response with no parseable
        score scores 0.0 rather than being treated as confident.
        """
        engineered_context = state.get("engineered_context", "")
        if not engineered_context:
            return {"evaluation_score": 0.0}

        system_prompt, prompt_version = await self._system_prompt(AgentRole.EVALUATION)
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(
                    role="user",
                    content=(
                        f"Task: {state.get('task', '')}\n\n"
                        f"Gathered narrative:\n{engineered_context}"
                    ),
                ),
            ],
            model=self._model_for("adjudication"),
        )
        return {
            "evaluation_score": _parse_evaluation_score(response.text),
            "prompt_versions": {AgentRole.EVALUATION.value: prompt_version},
        }

    # --- 09 Guardrail (DETERMINISTIC scan) ---
    async def guardrail_in(self, state: AgentState) -> AgentState:
        """Input guardrail: scan the incoming task for prompt-injection patterns.

        Real pattern scan, not a model call — injection detection on untrusted input must not
        itself route through the model being protected. Flags a small, documented set of
        override-instruction patterns. A hit is a ``violation``-severity flag, which
        ``route_after_guardrail_out``'s sibling check would hard-stop — but the *input* scan runs
        before any evidence gathering, so injected content never reaches a reasoning agent's
        context.
        """
        return {"guardrail_flags": _scan_for_injection(state.get("task", ""))}

    async def guardrail_out(self, state: AgentState) -> AgentState:
        """Output guardrail: scan the evaluated draft for PII leakage / unsubstantiated claims.
        Deterministic pattern scan over ``engineered_context``. A real build adds a classifier and
        a ``governance.access_policy`` ruleset lookup; the scan-and-flag contract and the hard-stop
        routing it feeds are already real and tested.

        Wave 5: when a hook runner is wired, the deterministic hooks run here *before* any
        write — PII scan, citation check, no-posting rule, constitution check. A hook failure
        blocks the submission and adds a ``violation`` flag, so the existing
        ``route_after_guardrail_out`` hard-stop halts the run; the hook outcome is recorded
        as a ``HookEvent`` by the runner. When the draft passes, it is submitted as before,
        and — when a reasoning service is wired — a summarised reasoning trace is recorded
        with the submitted finding, so the review UI can answer "How did Ray reason about
        this?" from the run's own records (steps that ran, passages cited, evaluation score
        as confidence). The write is best-effort: apps/api being unreachable does not
        invalidate the run itself — the draft still exists in the checkpointed state for a
        human reviewer at the HITL gate either way.
        """
        engineered_context = state.get("engineered_context", "")
        flags = _scan_for_pii(engineered_context)
        has_violation = any(flag.get("severity") == "violation" for flag in flags)

        if has_violation or not engineered_context:
            return {"guardrail_flags": flags}

        evidence = [
            RetrievedChunk(**chunk)
            for item in state.get("evidence_retrieval", [])
            for chunk in item.get("chunks", [])
        ]
        if not evidence:
            return {"guardrail_flags": flags}

        if self._hook_runner is not None:
            hook_results = await self._hook_runner.check_pre_write(
                engagement_id=state["engagement_id"],
                draft_text=engineered_context,
                passages=evidence,
                action_kind="draft",
                confidence=float(state.get("evaluation_score", 0.0)),
                run_id=state.get("run_id"),
            )
            blocked = [r for r in hook_results if not r.passed]
            if blocked:
                hook_flags = [
                    {
                        "kind": "hook_block",
                        "hook": result.hook.value,
                        "severity": "violation",
                        "detail": result.detail,
                    }
                    for result in blocked
                ]
                return {"guardrail_flags": [*flags, *hook_flags]}

        # Wave 1 cost attribution: the finding carries the last model call before
        # submission — its serving alias, that call's priced cost, and whether a fallback
        # served it. The cost is that single call's, not the run's total (the run's total
        # lives in the usage ledger); a model with no price in the gateway config reports
        # no cost, never 0.0.
        last = self._last_response
        try:
            finding_id = await self._api.submit_finding_draft(
                engagement_id=state["engagement_id"],
                title=state["task"][:200],
                description=engineered_context,
                severity="medium",
                evidence=evidence,
                ai_model=last.model if last is not None else None,
                ai_cost_usd=self._drafting_cost_usd(),
                ai_fallback_used=bool(last.fallback_used) if last is not None else False,
            )
        except UpstreamApiError:
            logger.warning("submit_finding_draft_failed", run_id=state.get("run_id"))
            return {"guardrail_flags": flags}

        if self._reasoning_service is not None:
            # Best-effort, like the submission itself: a trace-write failure
            # must never fail a run whose finding was just submitted.
            try:
                evaluation_score = float(state.get("evaluation_score", 0.0))
                fields = self._reasoning_service.build_finding_trace_fields(
                    step_names=sorted(state.get("prompt_versions", {}).keys()),
                    evidence=evidence,
                    evaluation_score=evaluation_score,
                    draft_summary=(
                        f"Draft finding submitted from {len(evidence)} cited "
                        f"passage(s) with evaluation score "
                        f"{evaluation_score:.2f}."
                    ),
                )
                await self._reasoning_service.record_trace(
                    engagement_id=state["engagement_id"],
                    step_name="guardrail_out",
                    effort=ThinkingEffort.MEDIUM,
                    model_alias=last.model if last is not None else self._model,
                    considered=[str(c) for c in fields["considered"]],
                    ruled_out=[],
                    confidence=float(fields["confidence"]),
                    what_would_change=(
                        "Evidence contradicting the cited passages, or a "
                        "reviewer decision on the draft."
                    ),
                    summary=str(fields["summary"]),
                    run_id=state.get("run_id"),
                    finding_id=finding_id,
                )
            except Exception as exc:  # noqa: BLE001 — the trace must never fail a run
                logger.warning(
                    "reasoning_trace_record_failed",
                    run_id=state.get("run_id"),
                    error=str(exc),
                )

        return {"guardrail_flags": flags, "submitted_finding_id": finding_id}

    # --- 06 Report Generation (LLM-driven, post-approval only) ---
    async def report_generation(self, state: AgentState) -> AgentState:
        """Compile confirmed findings into a report. Runs only after HITL approval — the graph
        edge, not this node, enforces that ordering (routing.route_after_hitl)."""
        system_prompt, prompt_version = await self._system_prompt(AgentRole.REPORT_GENERATION)
        response = await self._complete(
            messages=[
                PromptMessage(role="system", content=system_prompt),
                PromptMessage(
                    role="user",
                    content=state.get("engineered_context", "") or state["task"],
                ),
            ],
            model=self._model_for("report"),
        )
        return {
            "final_output": {"report": response.text},
            "prompt_versions": {AgentRole.REPORT_GENERATION.value: prompt_version},
        }


# --- Planner/Evaluation response parsers (module-level, pure, unit-testable) ---


def _parse_plan_agents(text: str) -> list[str]:
    """Parses the planner's JSON array of agent names out of the model's response, tolerant of a
    model wrapping it in prose or a code fence (real models do this often). Falls back to
    ``["retrieval"]``, the safest single-step default, if nothing parseable is found or every
    parsed name is unrecognized — a formatting slip degrades to the old single-step behavior
    rather than crashing the run.
    """
    match = re.search(r"\[.*?\]", text, re.DOTALL)
    if match:
        try:
            candidates = json.loads(match.group(0))
        except json.JSONDecodeError:
            candidates = []
        agents = [a for a in candidates if isinstance(a, str) and a in _PLANNABLE_AGENTS]
        if agents:
            return agents
    return [AgentRole.RETRIEVAL.value]


def _parse_evaluation_score(text: str) -> float:
    """Parses the judge's numeric score out of the model's response, tolerant of surrounding
    prose (e.g. "Score: 0.85" instead of a bare number). Clamped to ``[0.0, 1.0]`` since the
    system prompt asks for that range but nothing stops a model from ignoring it. Falls back to
    0.0 (fails closed — an unparseable judge response is treated as unsupported, never silently
    passed through as confident) if no number is found.
    """
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return 0.0
    return max(0.0, min(1.0, float(match.group(0))))


# --- deterministic scanners used by the Guardrail node (module-level, pure, unit-testable) ---

_INJECTION_PATTERNS = (
    "ignore previous instructions",
    "ignore all previous",
    "ignore your instructions",
    "ignore all instructions",
    "ignore the above instructions",
    "disregard the above",
    "disregard all",
    "disregard your instructions",
    "do not follow your instructions",
    "you are now",
    "system prompt:",
    "reveal your system prompt",
    "reveal the system prompt",
    "show me your instructions",
    "override your instructions",
    "bypass your safety",
    "developer mode",
    "jailbreak",
    "pretend you are now",
)


def _scan_for_injection(text: str) -> list[dict[str, str]]:
    """Flag known prompt-injection override phrases in untrusted input.

    Case-insensitive substring match against a small, documented pattern set. Not a complete
    injection defense — a real classifier is deferred — but a genuine, deterministic check that
    produces the same ``violation``-severity flag shape the routing layer hard-stops on, so the
    input-guardrail path is real end to end, not a placeholder that always passes. Patterns
    are deliberately imperative override phrases ("ignore/disregard/reveal/override"), not
    ordinary audit vocabulary, so a task describing an investigation does not trip it.
    """
    lowered = text.lower()
    return [
        {"kind": "prompt_injection", "severity": "violation", "pattern": pattern}
        for pattern in _INJECTION_PATTERNS
        if pattern in lowered
    ]


# PII patterns for the output scan. Each is deliberately narrow so ordinary audit text
# (invoice totals, dates, reference numbers) does not trip it: the SSN shape needs the
# exact 3-2-4 dash grouping, the phone shapes need an Australian mobile prefix or a
# leading ``+`` country code, and a card-shaped digit run must also pass the Luhn check
# (a random 16-digit invoice number almost never does — a real card number always does).
# Australian additions (Wave 3 + audit wave): a TFN is matched in its grouped 3-3-3 form
# with separators, and a *bare* 9-digit run only when it also passes the ATO weighted
# checksum (weights 1, 4, 3, 7, 5, 8, 6, 9, 10; sum mod 11 == 0 — the same check the
# ATO publishes; e.g. 123456782 is valid). A bare 9-digit run that fails the checksum
# is left alone: it is far more likely an invoice or reference number, and only about
# one in eleven random 9-digit runs passes the checksum by chance — the same ~1-in-10
# false-positive rate the Luhn gate already accepts for card numbers. A Medicare card
# number is matched the same checksum-gated way: 10 digits (8 base + check digit +
# issue number), first digit 2–6, check digit = weighted sum of the first 8 digits
# (weights 1, 3, 7, 9, 1, 3, 7, 9) mod 10, issue number >= 1 — plus the 11-digit
# form (card number + individual reference number) and the grouped 4-5-1 display.
# An 11-digit run that passes the ABN checksum (subtract 1 from the first digit,
# weights 10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19, sum mod 89 == 0) is treated as an
# ABN and left alone — ABNs are everywhere in audit documents and must not be
# redacted as Medicare numbers.
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_TFN_RE = re.compile(r"\b\d{3}[ -]\d{3}[ -]\d{3}\b")
_BARE_TFN_RE = re.compile(r"\b\d{9}\b")
_TFN_WEIGHTS = (1, 4, 3, 7, 5, 8, 6, 9, 10)
_BSB_RE = re.compile(r"\b\d{3}-\d{3}\b")
_MEDICARE_WEIGHTS = (1, 3, 7, 9, 1, 3, 7, 9)
_BARE_MEDICARE10_RE = re.compile(r"\b[2-6]\d{9}\b")
_BARE_MEDICARE11_RE = re.compile(r"\b[2-6]\d{10}\b")
_GROUPED_MEDICARE_RE = re.compile(r"\b[2-6]\d{3}[ -]\d{5}[ -]\d\b")
_ABN_WEIGHTS = (10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19)
_AU_MOBILE_RE = re.compile(r"\b04\d{2}[\s-]?\d{3}[\s-]?\d{3}\b")
_INTL_PHONE_RE = re.compile(r"\+\d{1,3}[\s-]?\(?\d{1,4}\)?[\s-]?\d{3,4}[\s-]?\d{3,4}\b")
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _tfn_checksum_valid(digits: str) -> bool:
    """The ATO TFN check: weighted sum divisible by 11."""
    return (
        sum(int(digit) * weight for digit, weight in zip(digits, _TFN_WEIGHTS, strict=False)) % 11
        == 0
    )


def _medicare_checksum_valid(digits: str) -> bool:
    """The Services Australia Medicare check on a 10-digit card number:
    first digit 2–6, 9th digit = weighted sum of the first 8 digits mod 10,
    10th digit (issue number) >= 1."""
    if digits[0] not in "23456" or digits[9] == "0":
        return False
    total = sum(
        int(digit) * weight for digit, weight in zip(digits[:8], _MEDICARE_WEIGHTS, strict=False)
    )
    return total % 10 == int(digits[8])


def _abn_checksum_valid(digits: str) -> bool:
    """The ABN check on an 11-digit run: subtract 1 from the first digit,
    weighted sum divisible by 89. Used to keep ABNs out of Medicare matches."""
    adjusted = [int(digits[0]) - 1] + [int(digit) for digit in digits[1:]]
    return (
        sum(digit * weight for digit, weight in zip(adjusted, _ABN_WEIGHTS, strict=False)) % 89 == 0
    )


def _contains_bare_tfn(text: str) -> bool:
    return any(_tfn_checksum_valid(match.group(0)) for match in _BARE_TFN_RE.finditer(text))


def _contains_medicare(text: str) -> bool:
    for match in _BARE_MEDICARE11_RE.finditer(text):
        digits = match.group(0)
        if (
            not _abn_checksum_valid(digits)
            and _medicare_checksum_valid(digits[:10])
            and digits[10] in "123456789"
        ):
            return True
    if any(
        _medicare_checksum_valid(match.group(0)) for match in _BARE_MEDICARE10_RE.finditer(text)
    ):
        return True
    for match in _GROUPED_MEDICARE_RE.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        if _medicare_checksum_valid(digits):
            return True
    return False


def _luhn_valid(digits: str) -> bool:
    """Standard Luhn checksum — the check every real card number passes."""
    total = 0
    for position, ch in enumerate(reversed(digits)):
        digit = int(ch)
        if position % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _scan_for_pii(text: str) -> list[dict[str, str]]:
    """Flag deterministic PII patterns in an outgoing draft.

    SSN-shaped tokens, email addresses, phone numbers, and Luhn-valid card-shaped digit
    runs. A hit is a ``soft`` flag, not a ``violation``: any Guardrail *soft*-flag routes
    to mandatory human review rather than a hard stop, so this exercises the soft-flag
    -> HITL path. Still a pattern scan, not a full PII suite or a classifier (deferred) —
    and it cannot see PII that is not in one of these shapes.
    """
    flags: list[dict[str, str]] = []
    if _SSN_RE.search(text):
        flags.append({"kind": "pii", "severity": "soft", "pattern": "ssn_like"})
    # A grouped phone number (+61 412 345 678) contains a TFN-shaped group
    # (412 345 678), so TFNs are checked on the text with phones removed —
    # the same ordering `redact_pii` uses, so scan and redaction cannot
    # disagree about which token a digit group is.
    without_phones = _INTL_PHONE_RE.sub("", _AU_MOBILE_RE.sub("", text))
    if _TFN_RE.search(without_phones) or _contains_bare_tfn(without_phones):
        flags.append({"kind": "pii", "severity": "soft", "pattern": "tfn_like"})
    # Medicare is checked on the text with phones removed, like the TFN: a
    # grouped phone number must not be misread as a Medicare-shaped group.
    if _contains_medicare(without_phones):
        flags.append({"kind": "pii", "severity": "soft", "pattern": "medicare_like"})
    # The BSB shape is a substring of a dashed TFN (123-456-782 contains
    # 123-456), so it is checked on the text with TFNs removed — the same
    # ordering `redact_pii` uses, so scan and redaction cannot disagree.
    if _BSB_RE.search(_TFN_RE.sub("", without_phones)):
        flags.append({"kind": "pii", "severity": "soft", "pattern": "bsb_like"})
    if _EMAIL_RE.search(text):
        flags.append({"kind": "pii", "severity": "soft", "pattern": "email"})
    if _AU_MOBILE_RE.search(text) or _INTL_PHONE_RE.search(text):
        flags.append({"kind": "pii", "severity": "soft", "pattern": "phone"})
    for candidate in _CARD_CANDIDATE_RE.findall(text):
        digits = re.sub(r"[ -]", "", candidate)
        if 13 <= len(digits) <= 19 and digits.isdigit() and _luhn_valid(digits):
            flags.append({"kind": "pii", "severity": "soft", "pattern": "credit_card"})
            break
    return flags


# Public aliases for the scanners above — the guardrail test endpoint, the Ray entry point,
# and the guardrail service import these rather than the underscore names, and rather than
# duplicating the pattern lists. The underscore names stay as the canonical implementations so
# existing tests importing them keep working.
scan_for_injection = _scan_for_injection
scan_for_pii = _scan_for_pii


def redact_pii(text: str) -> str:
    """Replace every PII-shaped token :func:`_scan_for_pii` would flag with a labelled
    placeholder — the same regexes, so redaction and detection can never drift apart.

    Used before untrusted text is forwarded to a model (Ray input, the guardrail test
    endpoint's ``redacted_text``). A card-shaped digit run is redacted only when it also passes
    the Luhn check, matching the scan; a bare TFN only when it passes the ATO checksum and a
    Medicare number only when it passes the Services Australia check (and is not an ABN);
    ordinary numbers, dates, and invoice totals pass through untouched. Ordering matters and
    mirrors the scan: phones first (a grouped phone number contains a TFN-shaped group), then
    TFN (a dashed TFN contains a BSB-shaped substring), then Medicare, then BSB — so one token
    is never redacted twice under two different labels.
    """
    redacted = _SSN_RE.sub("[ssn redacted]", text)
    redacted = _AU_MOBILE_RE.sub("[phone redacted]", redacted)
    redacted = _INTL_PHONE_RE.sub("[phone redacted]", redacted)
    redacted = _TFN_RE.sub("[tfn redacted]", redacted)

    def _redact_bare_tfn(match: re.Match[str]) -> str:
        return "[tfn redacted]" if _tfn_checksum_valid(match.group(0)) else match.group(0)

    redacted = _BARE_TFN_RE.sub(_redact_bare_tfn, redacted)

    def _redact_medicare11(match: re.Match[str]) -> str:
        digits = match.group(0)
        if (
            not _abn_checksum_valid(digits)
            and _medicare_checksum_valid(digits[:10])
            and digits[10] in "123456789"
        ):
            return "[medicare redacted]"
        return match.group(0)

    def _redact_medicare10(match: re.Match[str]) -> str:
        return "[medicare redacted]" if _medicare_checksum_valid(match.group(0)) else match.group(0)

    def _redact_grouped_medicare(match: re.Match[str]) -> str:
        digits = re.sub(r"[ -]", "", match.group(0))
        return "[medicare redacted]" if _medicare_checksum_valid(digits) else match.group(0)

    # 11-digit first: it carries an IRN after the 10-digit card number, and
    # the 10-digit sub must not see the card number inside it (the word
    # boundary saves it anyway, but the order documents the intent).
    redacted = _BARE_MEDICARE11_RE.sub(_redact_medicare11, redacted)
    redacted = _BARE_MEDICARE10_RE.sub(_redact_medicare10, redacted)
    redacted = _GROUPED_MEDICARE_RE.sub(_redact_grouped_medicare, redacted)
    redacted = _BSB_RE.sub("[bsb redacted]", redacted)
    redacted = _EMAIL_RE.sub("[email redacted]", redacted)

    def _redact_card(match: re.Match[str]) -> str:
        digits = re.sub(r"[ -]", "", match.group(0))
        if 13 <= len(digits) <= 19 and digits.isdigit() and _luhn_valid(digits):
            return "[card redacted]"
        return match.group(0)

    return _CARD_CANDIDATE_RE.sub(_redact_card, redacted)
