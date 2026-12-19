"""Shared pytest fixtures keeping tests isolated from workspace runtime logs."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_action_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Route CLI action logs during pytest into a per-test temp file by default."""
    monkeypatch.setenv("PBI_ACTION_LOG_PATH", str(tmp_path / "_pytest_actions.jsonl"))
