"""Unit tests for the SQL specialist node — the Phase 3 backend for
``run_sql_template``: the node lists templates, lets the model pick one as JSON,
validates the pick against the API's own list, runs it, and drafts only from the
rows it got back."""

from __future__ import annotations

from agent_orchestrator.application.nodes import AgentNodes
from tests.conftest import FakeApiClient, FakeLlmClient

_ENGAGEMENT = "eng-1"


def _nodes(llm: FakeLlmClient, api: FakeApiClient, model: str = "primary-model") -> AgentNodes:
    return AgentNodes(llm_client=llm, api_client=api, default_model=model)


def _state(task: str) -> dict[str, object]:
    return {"task": task, "engagement_id": _ENGAGEMENT}


async def test_sql_node_runs_the_template_the_model_picks() -> None:
    llm = FakeLlmClient(
        responses=[
            '{"template_key": "anomalies_by_severity", "params": {}}',
            "Three anomalies are open, two of them high severity.",
        ]
    )
    api = FakeApiClient(
        templates=[
            {
                "key": "anomalies_by_severity",
                "name": "Anomalies by severity",
                "description": "Anomaly counts.",
            }
        ],
        query_results={
            "template_key": "anomalies_by_severity",
            "columns": ["severity", "anomaly_count"],
            "rows": [{"severity": "high", "anomaly_count": 2}],
            "row_count": 1,
        },
    )
    nodes = _nodes(llm, api)
    result = await nodes.sql(_state("Show me anomalies by severity"))
    drafts = result["sql_results"]
    assert len(drafts) == 1
    assert drafts[0]["template_key"] == "anomalies_by_severity"
    assert drafts[0]["rows"] == [{"severity": "high", "anomaly_count": 2}]
    assert drafts[0]["row_count"] == 1
    assert "Three anomalies" in drafts[0]["draft"]
    # The second LLM call was grounded in the real rows, not the task alone.
    assert "anomaly_count" in llm.last_user_content


async def test_sql_node_with_no_templates_says_so() -> None:
    llm = FakeLlmClient()
    api = FakeApiClient(templates=[])
    nodes = _nodes(llm, api)
    result = await nodes.sql(_state("Show me anomalies"))
    assert "No query templates are available" in result["sql_results"][0]["draft"]
    assert llm.calls == []  # no model call was needed at all


async def test_sql_node_rejects_unparseable_selection() -> None:
    llm = FakeLlmClient(responses=["not json at all"])
    api = FakeApiClient(
        templates=[{"key": "anomalies_by_severity", "name": "A", "description": "D"}]
    )
    nodes = _nodes(llm, api)
    result = await nodes.sql(_state("Show me anomalies"))
    assert "could not select a query template" in result["sql_results"][0]["draft"]


async def test_sql_node_rejects_a_template_the_api_did_not_list() -> None:
    llm = FakeLlmClient(responses=['{"template_key": "drop_table", "params": {}}'])
    api = FakeApiClient(
        templates=[{"key": "anomalies_by_severity", "name": "A", "description": "D"}]
    )
    nodes = _nodes(llm, api)
    result = await nodes.sql(_state("Show me anomalies"))
    assert "not one of the available templates" in result["sql_results"][0]["draft"]


async def test_sql_node_reports_empty_rows_honestly() -> None:
    llm = FakeLlmClient(
        responses=[
            '{"template_key": "findings_by_status", "params": {}}',
            "No findings have been recorded yet.",
        ]
    )
    api = FakeApiClient(
        templates=[{"key": "findings_by_status", "name": "F", "description": "D"}],
        query_results={
            "template_key": "findings_by_status",
            "columns": ["status", "finding_count"],
            "rows": [],
            "row_count": 0,
        },
    )
    nodes = _nodes(llm, api)
    result = await nodes.sql(_state("How many findings are there?"))
    draft = result["sql_results"][0]
    assert draft["row_count"] == 0
    assert draft["rows"] == []
    assert "No rows returned" in llm.last_user_content
