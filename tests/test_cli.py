from __future__ import annotations

import importlib

import pytest
from typer.testing import CliRunner

from pulse.cli import app

runner = CliRunner()

COMMANDS = [
    "ingest",
    "analyze",
    "compose",
    "deliver",
    "run",
    "preview",
    "serve",
    "doctor",
    "prune",
    "state",
    "eval",
]


def test_help_lists_all_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.output


def test_eval_rejects_later_phases() -> None:
    result = runner.invoke(app, ["eval", "--phase", "5"])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "package",
    ["ingest", "process", "store", "analysis", "compose", "render", "deliver", "llm", "prompts"],
)
def test_package_skeleton(package: str) -> None:
    importlib.import_module(f"pulse.{package}")
