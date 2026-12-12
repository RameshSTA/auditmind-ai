"""Unit tests for wiring versioned prompts into the graph nodes.

The fallback behaviour must be exact: a graph built without a prompt resolver (every existing
test's construction) sends the same hardcoded system prompts as before. With a resolver, a
stored active version replaces the fallback for that role only — and a resolver that returns
``None`` falls back per role.
"""

from __future__ import annotations

from agent_orchestrator.application.nodes import AgentNodes, default_role_prompts
from agent_orchestrator.domain.agents import AgentRole, PromptVersionStatus
from agent_orchestrator.domain.entities import PromptVersion, RetrievedChunk
from tests.conftest import FakeApiClient, FakeLlmClient


class _FakeResolver:
    """A ``PromptResolver`` returning one canned active version per role (or nothing)."""

    def __init__(self, versions: dict[AgentRole, str]) -> None:
        self._versions = versions
        self.asked_for: list[AgentRole] = []

    async def get_active(self, role: AgentRole) -> PromptVersion | None:
        self.asked_for.append(role)
        content = self._versions.get(role)
        if content is None:
            return None
        return PromptVersion(
            id=f"stored-{role.value}",
            role=role,
            version=3,
            content=content,
            model_alias="primary-model",
            status=PromptVersionStatus.ACTIVE,
        )


def _system_content(llm: FakeLlmClient) -> str:
    return next(m.content for m in llm.message_calls[-1] if m.role == "system")


async def test_nodes_without_a_resolver_use_the_exact_hardcoded_prompts() -> None:
    llm = FakeLlmClient(default_text='["retrieval"]')
    nodes = AgentNodes(llm, FakeApiClient(), default_model="fast-model")

    await nodes.planner({"task": "Investigate vendor X"})

    assert _system_content(llm) == default_role_prompts()[AgentRole.PLANNER]


async def test_nodes_with_a_resolver_use_the_stored_active_prompt() -> None:
    llm = FakeLlmClient(default_text='["retrieval"]')
    resolver = _FakeResolver({AgentRole.PLANNER: "You are the custom Planner. Be thorough."})
    nodes = AgentNodes(llm, FakeApiClient(), default_model="fast-model", prompt_resolver=resolver)

    await nodes.planner({"task": "Investigate vendor X"})

    assert _system_content(llm) == "You are the custom Planner. Be thorough."
    assert resolver.asked_for == [AgentRole.PLANNER]


async def test_nodes_fall_back_per_role_when_the_resolver_has_no_version() -> None:
    llm = FakeLlmClient(default_text="a cited draft")
    resolver = _FakeResolver({AgentRole.RETRIEVAL: "Custom retrieval prompt."})
    nodes = AgentNodes(
        llm,
        FakeApiClient(
            chunks=[RetrievedChunk(chunk_id="c1", document_id="d1", text="a cited draft", rank=0.5)]
        ),
        default_model="fast-model",
        prompt_resolver=resolver,
    )

    await nodes.planner({"task": "Investigate vendor X"})
    planner_prompt = _system_content(llm)
    await nodes.retrieval(
        {"task": "Investigate vendor X", "engagement_id": "e1"},
    )
    retrieval_prompt = _system_content(llm)

    assert planner_prompt == default_role_prompts()[AgentRole.PLANNER]
    assert retrieval_prompt == "Custom retrieval prompt."
    assert resolver.asked_for == [AgentRole.PLANNER, AgentRole.RETRIEVAL]


async def test_evaluation_node_uses_the_resolved_judge_prompt() -> None:
    llm = FakeLlmClient(default_text="0.9")
    resolver = _FakeResolver({AgentRole.EVALUATION: "Judge strictly. Score 0 to 1."})
    nodes = AgentNodes(llm, FakeApiClient(), default_model="fast-model", prompt_resolver=resolver)

    result = await nodes.evaluation(
        {"task": "Did revenue rise?", "engineered_context": "Revenue rose. [chunk:c1]"},
    )

    assert result["evaluation_score"] == 0.9
    # The judge prompt version the node ran on is recorded on the run state.
    assert result["prompt_versions"] == {"evaluation": "stored-evaluation"}
    assert _system_content(llm) == "Judge strictly. Score 0 to 1."
