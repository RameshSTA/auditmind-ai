"""Saga: forward order, reverse compensation, error collection."""

from __future__ import annotations

import pytest

from auditmind_api.shared.saga import Context, Saga, SagaFailed


def _recorder() -> tuple[list[str], object]:
    log: list[str] = []

    def act(name: str, *, fail: bool = False):  # type: ignore[no-untyped-def]
        async def run(ctx: Context) -> None:
            log.append(name)
            if fail:
                raise RuntimeError(f"{name} boom")
            ctx[name] = True

        return run

    return log, act


async def test_success_runs_in_order_and_shares_context() -> None:
    log, act = _recorder()
    saga = Saga().step("a", act("a"), act("undo-a")).step("b", act("b"), act("undo-b"))  # type: ignore[operator]
    ctx = await saga.run()
    assert log == ["a", "b"]
    assert ctx == {"a": True, "b": True}


async def test_failure_compensates_completed_steps_in_reverse() -> None:
    log, act = _recorder()
    saga = (
        Saga()
        .step("a", act("a"), act("undo-a"))  # type: ignore[operator]
        .step("b", act("b"), act("undo-b"))  # type: ignore[operator]
        .step("c", act("c", fail=True), act("undo-c"))  # type: ignore[operator]
        .step("d", act("d"), act("undo-d"))  # type: ignore[operator]
    )
    with pytest.raises(SagaFailed) as info:
        await saga.run()
    assert log == ["a", "b", "c", "undo-b", "undo-a"]  # c never completed, d never ran
    assert info.value.failed_step == "c"
    assert info.value.compensated == ["b", "a"]
    assert isinstance(info.value.cause, RuntimeError)
    assert not info.value.compensation_errors


async def test_steps_without_compensation_are_skipped() -> None:
    log, act = _recorder()
    saga = (
        Saga()
        .step("a", act("a"), act("undo-a"))  # type: ignore[operator]
        .step("b", act("b"))  # type: ignore[operator]
        .step("c", act("c", fail=True))  # type: ignore[operator]
    )
    with pytest.raises(SagaFailed) as info:
        await saga.run()
    assert log == ["a", "b", "c", "undo-a"]
    assert info.value.compensated == ["a"]


async def test_compensation_failure_does_not_stop_unwinding() -> None:
    log, act = _recorder()
    saga = (
        Saga()
        .step("a", act("a"), act("undo-a"))  # type: ignore[operator]
        .step("b", act("b"), act("undo-b", fail=True))  # type: ignore[operator]
        .step("c", act("c", fail=True))  # type: ignore[operator]
    )
    with pytest.raises(SagaFailed) as info:
        await saga.run()
    assert log == ["a", "b", "c", "undo-b", "undo-a"]
    assert info.value.compensated == ["a"]
    assert [name for name, _ in info.value.compensation_errors] == ["b"]
