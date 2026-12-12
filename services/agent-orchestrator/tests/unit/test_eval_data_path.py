"""Regression: the standing/golden eval sets must be found from an installed image, where
``Path(__file__).parents[3]`` is not the service root (the standing-cases endpoint returned 500)."""

from pathlib import Path

from agent_orchestrator.application.eval_data import eval_data_path
from agent_orchestrator.application.golden_eval import DEFAULT_GOLDEN_CASES_PATH, load_golden_cases
from agent_orchestrator.application.standing_eval import (
    DEFAULT_STANDING_CASES_PATH,
    load_standing_cases,
)


def test_default_paths_exist_and_load() -> None:
    assert DEFAULT_STANDING_CASES_PATH.is_file()
    assert DEFAULT_GOLDEN_CASES_PATH.is_file()
    assert load_standing_cases()
    assert load_golden_cases()


def test_falls_back_to_working_directory(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    data = tmp_path / "tests" / "eval"
    data.mkdir(parents=True)
    (data / "only_in_cwd.json").write_text("[]")
    monkeypatch.chdir(tmp_path)
    assert eval_data_path("only_in_cwd.json") == data / "only_in_cwd.json"


def test_missing_file_returns_checkout_path_for_a_clear_error(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.chdir(tmp_path)
    assert eval_data_path("nope.json").name == "nope.json"
