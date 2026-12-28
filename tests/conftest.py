from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from pulse.config import LLM_KEY_VARS, MCP_TOKEN_VAR

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated project root with the default config and fake credentials."""
    shutil.copytree(REPO_ROOT / "config", tmp_path / "config")
    for var in (*LLM_KEY_VARS.values(), MCP_TOKEN_VAR):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PULSE_ROOT", str(tmp_path))
    (tmp_path / ".env").write_text("GROQ_API_KEY=test-key\nMCP_AUTH_TOKEN=test-token\n")
    return tmp_path


@pytest.fixture(autouse=True)
def fake_mcp(monkeypatch: pytest.MonkeyPatch):
    """Keep every test away from the real MCP server."""
    from deliver_helpers import FakeMCP

    from pulse.deliver import mcp_client

    fake = FakeMCP()
    monkeypatch.setattr(mcp_client, "open_client", fake.open_client)
    return fake
