from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from pulse.config import ConfigError, load_settings


def edit_yaml(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data))


def set_value(section: str, key: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        data[section][key] = value

    return change


def test_default_config_loads(project: Path) -> None:
    settings = load_settings(project)
    assert settings.pulse.app.sources == ["play_store"]
    assert settings.pulse.app.play_store_id == "com.nextbillion.groww"
    assert settings.pulse.window.weeks == 12
    assert settings.pulse.analysis.max_themes == 7
    assert settings.pulse.note.max_words == 250
    assert set(settings.mcp.operations) == {"append_doc", "send_email"}


@pytest.mark.parametrize(
    ("section", "key", "value", "message"),
    [
        ("window", "weeks", 4, "greater than or equal to 8"),
        ("window", "weeks", 7, "greater than or equal to 8"),
        ("window", "weeks", 13, "less than or equal to 12"),
        ("analysis", "max_themes", 8, "less than or equal to 7"),
        ("note", "max_words", 400, "less than or equal to 250"),
        ("note", "max_words", 251, "less than or equal to 250"),
        ("app", "sources", ["twitter"], "unknown source"),
        ("window", "timezone", "Mars/Olympus", "unknown timezone"),
        ("delivery", "email_to", "a@example.com,b@example.com", "one bare email address"),
        ("delivery", "email_to", "<self-or-alias@example.com>", "one bare email address"),
        ("delivery", "document", "https://example.com/doc", "Google Doc ID"),
    ],
)
def test_invalid_pulse_config_rejected(
    project: Path, section: str, key: str, value: Any, message: str
) -> None:
    edit_yaml(project / "config" / "pulse.yaml", set_value(section, key, value))
    with pytest.raises(ConfigError) as exc:
        load_settings(project)
    assert f"{section}.{key}" in str(exc.value)
    assert message in str(exc.value)


@pytest.mark.parametrize(
    ("section", "key", "value"), [("window", "weeks", 8), ("note", "max_words", 50)]
)
def test_boundary_values_accepted(project: Path, section: str, key: str, value: int) -> None:
    edit_yaml(project / "config" / "pulse.yaml", set_value(section, key, value))
    assert getattr(getattr(load_settings(project).pulse, section), key) == value


@pytest.mark.parametrize("tool", ["send_email", "gmail_send_draft", "sendMessage", "SEND"])
def test_send_tool_rejected_outside_send_email(project: Path, tool: str) -> None:
    def change(data: dict[str, Any]) -> None:
        data["operations"]["append_doc"]["tool"] = tool

    edit_yaml(project / "config" / "mcp.yaml", change)
    with pytest.raises(ConfigError, match="send tool .* is not allowed"):
        load_settings(project)


def _op(name: str, key: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        data["operations"][name][key] = value

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_op("append_doc", "server", "nope"), "unknown server"),
        (lambda d: d["operations"].pop("send_email"), "missing operation"),
        (lambda d: d["operations"].update(create_draft={}), "unknown operation"),
        (_op("send_email", "args_map", {"to": "to"}), "args_map is missing"),
        (
            _op("send_email", "args_map", {"to": "to", "subject": "s", "body": "b", "cc": "cc"}),
            "unknown keys cc",
        ),
        (
            _op("send_email", "args_map", {"to": "bcc", "subject": "s", "body": "b"}),
            "extra recipients",
        ),
        (_op("send_email", "result_map", {}), "result_map is missing"),
        (_op("send_email", "tool", "append_to_google_doc"), "different tool"),
        (
            lambda d: d["servers"]["email_docs"].update(url="http://example.com/mcp"),
            "https URL",
        ),
        (
            lambda d: d["servers"]["email_docs"].update(url="https://example.com/mcp?token=x"),
            "must not contain credentials",
        ),
    ],
)
def test_invalid_mcp_config_rejected(
    project: Path, change: Callable[[dict[str, Any]], None], message: str
) -> None:
    edit_yaml(project / "config" / "mcp.yaml", change)
    with pytest.raises(ConfigError, match=message):
        load_settings(project)


@pytest.mark.parametrize("name", ["pulse.yaml", "mcp.yaml"])
def test_missing_config_file(project: Path, name: str) -> None:
    (project / "config" / name).unlink()
    with pytest.raises(ConfigError, match=f"missing config file: .*{name}"):
        load_settings(project)


def test_malformed_yaml(project: Path) -> None:
    (project / "config" / "pulse.yaml").write_text("app: [unclosed")
    with pytest.raises(ConfigError, match="cannot read"):
        load_settings(project)


def test_secrets_from_env_file_and_environment(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = load_settings(project).secrets.llm_key("groq")
    assert key is not None and key.get_secret_value() == "test-key"

    monkeypatch.setenv("GROQ_API_KEY", "from-env")
    key = load_settings(project).secrets.llm_key("groq")
    assert key is not None and key.get_secret_value() == "from-env"
    assert "from-env" not in repr(load_settings(project))


def test_blank_key_counts_as_missing(project: Path) -> None:
    (project / ".env").write_text("GROQ_API_KEY=\n")
    assert load_settings(project).secrets.llm_key("groq") is None
