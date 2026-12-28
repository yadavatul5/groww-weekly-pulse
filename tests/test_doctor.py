from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pulse.cli import app
from pulse.config import db_path
from pulse.doctor import run_checks
from pulse.store.db import connect

runner = CliRunner()


def failures(root: Path) -> list[str]:
    return [check.name for check in run_checks(root) if not check.ok]


def test_all_checks_pass(project: Path) -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert result.output.count("[PASS]") == 5
    assert "test-key" not in result.output
    assert "test-token" not in result.output


def test_missing_mcp_token(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from deliver_helpers import real_open_client

    from pulse.deliver import mcp_client

    monkeypatch.setattr(mcp_client, "open_client", real_open_client)
    (project / ".env").write_text("GROQ_API_KEY=test-key\n")
    checks = {c.name: c for c in run_checks(project)}
    assert not checks["mcp"].ok
    assert "MCP_AUTH_TOKEN is not set" in checks["mcp"].detail


def test_missing_document(project: Path) -> None:
    import yaml

    path = project / "config" / "pulse.yaml"
    data = yaml.safe_load(path.read_text())
    data["delivery"]["document"] = None
    path.write_text(yaml.safe_dump(data))
    assert failures(project) == ["delivery"]


def test_missing_config(project: Path) -> None:
    (project / "config" / "pulse.yaml").unlink()
    assert failures(project) == ["config"]
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "[FAIL] config" in result.output
    assert "missing config file" in result.output


def test_invalid_config(project: Path) -> None:
    path = project / "config" / "pulse.yaml"
    path.write_text(path.read_text().replace("weeks: 12", "weeks: 4"))
    assert failures(project) == ["config"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_read_only_database(project: Path) -> None:
    path = db_path(project)
    connect(path).close()
    path.chmod(0o444)
    try:
        assert failures(project) == ["database"]
        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == 1
        assert "[FAIL] database" in result.output
    finally:
        path.chmod(0o644)


def test_corrupt_database(project: Path) -> None:
    path = db_path(project)
    path.parent.mkdir()
    path.write_bytes(b"this is not a sqlite database" * 10)
    assert failures(project) == ["database"]


def test_missing_llm_key(project: Path) -> None:
    (project / ".env").unlink()
    assert failures(project) == ["llm"]
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "GROQ_API_KEY is not set" in result.output


def test_key_for_other_provider_does_not_count(project: Path) -> None:
    (project / ".env").write_text("ANTHROPIC_API_KEY=test-key\n")
    assert failures(project) == ["llm"]
