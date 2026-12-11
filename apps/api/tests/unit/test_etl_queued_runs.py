"""Queued ETL runs: a pending row is recorded first, a worker executes it later, and a
repeated delivery of the same job does nothing the second time."""

from __future__ import annotations

import pytest

from auditmind_api.etl.domain.entities import PipelineRunStatus
from auditmind_api.shared.errors import NotFoundError, ValidationError
from tests.unit.test_phase7_etl import _ACTOR, _ENGAGEMENT, _OTHER_ENGAGEMENT, _service


async def test_queue_pipeline_run_records_pending_without_executing() -> None:
    service, repo, audit = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    run = await service.queue_pipeline_run(
        definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    assert run.status is PipelineRunStatus.PENDING
    assert not run.stage_results
    assert not repo.edges
    assert not any(e["action"].startswith("etl.pipeline_run") for e in audit.events)


async def test_execute_queued_run_completes_the_same_row() -> None:
    service, repo, audit = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    queued = await service.queue_pipeline_run(
        definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    done = await service.execute_queued_run(queued.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    assert done.id == queued.id
    assert done.status is PipelineRunStatus.SUCCEEDED
    assert len(done.stage_results) == 4
    assert repo.edges
    assert any(e["action"] == "etl.pipeline_run_succeeded" for e in audit.events)


async def test_redelivered_job_does_not_run_twice() -> None:
    service, repo, audit = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    queued = await service.queue_pipeline_run(
        definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    await service.execute_queued_run(queued.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    edges, events = len(repo.edges), len(audit.events)
    again = await service.execute_queued_run(queued.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    assert again.status is PipelineRunStatus.SUCCEEDED
    assert (len(repo.edges), len(audit.events)) == (edges, events)


async def test_queue_refuses_deactivated_pipeline() -> None:
    service, _, _ = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    await service.set_definition_active(
        definition.id, active=False, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    with pytest.raises(ValidationError):
        await service.queue_pipeline_run(definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR)


async def test_execute_queued_run_is_scoped_to_engagement() -> None:
    service, _, _ = _service()
    definition = await service.ensure_example_pipeline(engagement_id=_ENGAGEMENT, actor_id=_ACTOR)
    queued = await service.queue_pipeline_run(
        definition.id, engagement_id=_ENGAGEMENT, actor_id=_ACTOR
    )
    with pytest.raises(NotFoundError):
        await service.execute_queued_run(
            queued.id, engagement_id=_OTHER_ENGAGEMENT, actor_id=_ACTOR
        )
