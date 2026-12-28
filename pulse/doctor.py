"""Health checks behind `pulse doctor`."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pulse.config import LLM_KEY_VARS, ConfigError, Settings, db_path, load_secrets, load_settings
from pulse.store.db import MigrationError, check_writable


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _check_config(root: Path) -> tuple[Check, Settings | None]:
    try:
        settings = load_settings(root)
    except ConfigError as exc:
        return Check("config", False, str(exc)), None
    sources = ", ".join(settings.pulse.app.sources)
    detail = f"valid (sources: {sources}; window: {settings.pulse.window.weeks} weeks)"
    return Check("config", True, detail), settings


def _check_database(root: Path) -> Check:
    path = db_path(root)
    try:
        version = check_writable(path)
    except (OSError, sqlite3.Error, MigrationError) as exc:
        return Check("database", False, f"{path} is not writable: {exc}")
    return Check("database", True, f"{path} is writable (schema v{version})")


def _check_llm(root: Path, settings: Settings | None) -> Check:
    if settings is None:
        secrets = load_secrets(root)
        present = [var for provider, var in LLM_KEY_VARS.items() if secrets.llm_key(provider)]
        if present:
            return Check("llm", True, f"{', '.join(present)} present (provider unknown)")
        return Check(
            "llm",
            False,
            f"no LLM API key found; set one of {', '.join(LLM_KEY_VARS.values())} in .env",
        )

    provider = settings.pulse.llm.provider
    var = LLM_KEY_VARS[provider]
    if settings.secrets.llm_key(provider):
        return Check("llm", True, f"{var} present")
    return Check("llm", False, f"{var} is not set; add it to .env for provider {provider!r}")


def _check_delivery(settings: Settings) -> Check:
    delivery = settings.pulse.delivery
    if delivery.doc_id is None:
        return Check("delivery", False, "delivery.document is not set in config/pulse.yaml")
    return Check("delivery", True, f"doc {delivery.doc_id}, email to {delivery.email_to}")


def check_mcp(settings: Settings) -> Check:
    """Connect to each MCP server and verify every mapped tool."""
    from pulse.deliver.adapters import Adapter, AdapterError
    from pulse.deliver.mcp_client import MCPClientError, MCPSession, run_with_servers

    adapter = Adapter(settings.mcp)
    operations = settings.mcp.operations

    async def inspect(sessions: dict[str, MCPSession]) -> list[str]:
        problems = []
        for name, op in operations.items():
            try:
                adapter.check_operation(name, sessions[op.server].tools)
            except AdapterError as exc:
                problems.append(str(exc))
        return problems

    try:
        problems = run_with_servers(settings, [op.server for op in operations.values()], inspect)
    except MCPClientError as exc:
        return Check("mcp", False, str(exc))
    if problems:
        return Check("mcp", False, "\n".join(problems))
    tools = ", ".join(op.tool for op in operations.values())
    return Check("mcp", True, f"connected; tools ready: {tools}")


def run_checks(root: Path) -> list[Check]:
    config_check, settings = _check_config(root)
    checks = [config_check, _check_database(root), _check_llm(root, settings)]
    if settings is not None:
        checks += [_check_delivery(settings), check_mcp(settings)]
    return checks
