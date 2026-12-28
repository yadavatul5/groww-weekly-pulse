from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from compose_helpers import RUN, FakeLLM, seed_run
from deliver_helpers import FakeMCP, real_open_client
from mcp.types import CallToolResult, TextContent
from typer.testing import CliRunner

from pulse.cli import app
from pulse.compose.composer import compose, out_dir
from pulse.config import Settings
from pulse.deliver import mcp_client
from pulse.deliver.adapters import Adapter, AdapterError
from pulse.deliver.deliver import REQUEST_FILE, DeliveryError, deliver, resolve
from pulse.doctor import check_mcp
from pulse.models import PulseNote
from pulse.render.renderer import render_doc_text
from pulse.store.db import session
from pulse.store.delivery import claim_step, load_state

runner = CliRunner()
DOC = "append_to_google_doc"
EMAIL = "send_email"


@pytest.fixture
def settings(project: Path) -> Settings:
    settings = seed_run(project)
    compose(settings, RUN, FakeLLM())
    return settings


def state(settings: Settings):
    with session(settings.db_path) as conn:
        return load_state(conn, RUN)


def note(settings: Settings) -> PulseNote:
    return PulseNote.model_validate_json((out_dir(settings, RUN) / "note.json").read_text())


def change_note(settings: Settings) -> None:
    current = note(settings)
    current.themes[0].one_liner = "a different summary"
    (out_dir(settings, RUN) / "note.json").write_text(current.model_dump_json())


def test_delivery_sequence_and_arguments(settings: Settings, fake_mcp: FakeMCP) -> None:
    result = deliver(settings, RUN)
    assert fake_mcp.tools_called == [DOC, EMAIL]
    doc_id = settings.pulse.delivery.doc_id
    url = f"https://docs.google.com/document/d/{doc_id}/edit"
    pulse = note(settings)

    doc_args = fake_mcp.calls[0][1]
    assert doc_args == {"document": doc_id, "text": render_doc_text(pulse, RUN)}
    text = doc_args["text"]
    assert text.startswith(f"Groww Weekly Pulse — {pulse.week_label}\n{pulse.period}\n")
    for heading in ("Top themes", "What users said", "Three actions"):
        assert f"\n\n{heading}\n" in text
    for i, theme in enumerate(pulse.themes, 1):
        assert f"{i}. {theme.label} ({theme.share_pct}%" in text
        assert theme.one_liner in text
    for quote in pulse.quotes:
        assert f'"{quote.text}"' in text
    for i, action in enumerate(pulse.actions, 1):
        assert f"{i}. {action.title} — {action.detail} ({action.theme_label})" in text

    email = fake_mcp.calls[1][1]
    assert email["to"] == [settings.pulse.delivery.email_to]
    assert email["subject"] == f"Groww Weekly Pulse — {RUN}"
    assert email["body"].startswith(f"Google Doc: {url}\n\n")
    assert email["body"].split("\n\n", 1)[1].strip() in text

    saved = state(settings)
    assert (saved.status, saved.doc_id, saved.doc_url, saved.message_id) == (
        "delivered",
        doc_id,
        url,
        "msg-1",
    )
    assert saved.pending_step is None and result.delivered
    with session(settings.db_path) as conn:
        manifest = json.loads(conn.execute("SELECT manifest_json FROM runs").fetchone()[0])
    assert manifest["delivery"]["doc_url"] == url
    assert manifest["delivery"]["message_id"] == "msg-1"


def test_reruns_do_not_duplicate(settings: Settings, fake_mcp: FakeMCP) -> None:
    for _ in range(3):
        result = runner.invoke(app, ["deliver", "--run", RUN])
        assert result.exit_code == 0, result.output
    assert fake_mcp.tools_called == [DOC, EMAIL]
    assert fake_mcp.connections == 1
    assert "Skipped send_email" in result.output


def test_recompose_after_delivery_is_not_resent(settings: Settings, fake_mcp: FakeMCP) -> None:
    deliver(settings, RUN)
    change_note(settings)
    with session(settings.db_path) as conn:
        conn.execute("UPDATE runs SET status = 'validated'")
    result = deliver(settings, RUN)
    assert result.note_changed and result.delivered
    assert fake_mcp.tools_called == [DOC, EMAIL]


def test_partial_failure_resumes_with_email(settings: Settings, fake_mcp: FakeMCP) -> None:
    fake_mcp.failures[EMAIL] = ["RATE_LIMITED"]
    with pytest.raises(DeliveryError, match="RATE_LIMITED"):
        deliver(settings, RUN)
    saved = state(settings)
    assert saved.status == "validated"
    assert saved.doc_id and saved.message_id is None and saved.pending_step is None

    deliver(settings, RUN)
    assert fake_mcp.tools_called == [DOC, EMAIL, EMAIL]
    assert state(settings).status == "delivered"


def test_changed_note_blocks_resume(settings: Settings, fake_mcp: FakeMCP) -> None:
    fake_mcp.failures[EMAIL] = ["UPSTREAM_ERROR"]
    with pytest.raises(DeliveryError):
        deliver(settings, RUN)
    change_note(settings)
    with pytest.raises(DeliveryError, match="changed after it was appended"):
        deliver(settings, RUN)
    assert fake_mcp.tools_called == [DOC, EMAIL]


def test_failed_doc_sends_nothing(settings: Settings, fake_mcp: FakeMCP) -> None:
    fake_mcp.failures[DOC] = ["AUTH_REQUIRED"]
    result = runner.invoke(app, ["deliver", "--run", RUN])
    assert result.exit_code == 1
    assert "AUTH_REQUIRED" in result.output
    assert fake_mcp.tools_called == [DOC]
    saved = state(settings)
    assert saved.status == "validated" and saved.doc_id is None and saved.delivered_hash is None


@pytest.mark.parametrize("tool", [DOC, EMAIL])
def test_unknown_outcome_blocks_retry(settings: Settings, fake_mcp: FakeMCP, tool: str) -> None:
    fake_mcp.failures[tool] = ["UNKNOWN_OUTCOME"]
    with pytest.raises(DeliveryError, match="--resolve"):
        deliver(settings, RUN)
    before = list(fake_mcp.tools_called)
    with pytest.raises(DeliveryError, match="unknown"):
        deliver(settings, RUN)
    assert fake_mcp.tools_called == before
    assert state(settings).status == "validated"


def test_resolve_done_and_retry(settings: Settings, fake_mcp: FakeMCP) -> None:
    fake_mcp.failures[DOC] = ["UNKNOWN_OUTCOME"]
    with pytest.raises(DeliveryError):
        deliver(settings, RUN)
    result = runner.invoke(app, ["deliver", "--run", RUN, "--resolve", "done"])
    assert result.exit_code == 0, result.output

    fake_mcp.failures[EMAIL] = ["UNKNOWN_OUTCOME"]
    with pytest.raises(DeliveryError):
        deliver(settings, RUN)
    resolve(settings, RUN, "retry")
    deliver(settings, RUN)
    assert fake_mcp.tools_called == [DOC, EMAIL, EMAIL]
    assert state(settings).status == "delivered"


def test_resolve_email_done(settings: Settings, fake_mcp: FakeMCP) -> None:
    fake_mcp.failures[EMAIL] = ["UNKNOWN_OUTCOME"]
    with pytest.raises(DeliveryError):
        deliver(settings, RUN)
    assert resolve(settings, RUN, "done").status == "delivered"
    with pytest.raises(DeliveryError, match="no pending"):
        resolve(settings, RUN, "done")


def test_wrong_doc_in_result_is_unknown(settings: Settings, fake_mcp: FakeMCP) -> None:
    fake_mcp.overrides[DOC] = {"document_id": "someOtherDocument"}
    with pytest.raises(DeliveryError, match="different doc"):
        deliver(settings, RUN)
    assert state(settings).pending_step == "append_doc"
    assert fake_mcp.tools_called == [DOC]


def test_crash_mid_call_stays_pending(
    settings: Settings, fake_mcp: FakeMCP, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(self, tool, arguments):
        raise KeyboardInterrupt

    monkeypatch.setattr(mcp_client.MCPSession, "call", boom)
    with pytest.raises(BaseException):  # noqa: B017
        deliver(settings, RUN)
    assert state(settings).pending_step == "append_doc"


def test_concurrent_claim_is_refused(settings: Settings) -> None:
    with session(settings.db_path) as conn:
        assert claim_step(conn, RUN, "append_doc", "h")
        assert not claim_step(conn, RUN, "append_doc", "h")


def test_dry_run_makes_no_calls(settings: Settings, fake_mcp: FakeMCP) -> None:
    result = runner.invoke(app, ["deliver", "--run", RUN, "--dry-run"])
    assert result.exit_code == 0, result.output
    calls = json.loads(result.output.split("\n", 1)[1])
    assert [c["tool"] for c in calls] == [DOC, EMAIL]
    assert fake_mcp.connections == 0
    assert state(settings).status == "validated"
    deliver(settings, RUN)
    assert [c["arguments"] for c in calls] == [args for _, args in fake_mcp.calls]
    assert "nothing left" in runner.invoke(app, ["deliver", "--run", RUN, "--dry-run"]).output


def test_invalid_note_is_not_delivered(settings: Settings, fake_mcp: FakeMCP) -> None:
    current = note(settings)
    current.quotes[0].text = "this was never written by anyone"
    (out_dir(settings, RUN) / "note.json").write_text(current.model_dump_json())
    with pytest.raises(DeliveryError, match="failed validation"):
        deliver(settings, RUN)
    assert fake_mcp.connections == 0


def test_uncomposed_run_is_not_delivered(project: Path, fake_mcp: FakeMCP) -> None:
    settings = seed_run(project)
    with pytest.raises(DeliveryError, match="pulse compose"):
        deliver(settings, RUN)
    with pytest.raises(DeliveryError, match="no run"):
        deliver(settings, "2026-W01")
    assert fake_mcp.connections == 0


def test_missing_document_setting(settings: Settings) -> None:
    settings.pulse.delivery.document = None
    with pytest.raises(DeliveryError, match="delivery.document"):
        deliver(settings, RUN)


def test_tab_from_document_url(settings: Settings, fake_mcp: FakeMCP) -> None:
    doc_id = settings.pulse.delivery.doc_id
    settings.pulse.delivery.document = f"https://docs.google.com/document/d/{doc_id}/edit?tab=t.2"
    deliver(settings, RUN)
    assert fake_mcp.calls[0][1]["tab_id"] == "t.2"


def test_doctor_reports_missing_tool(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeMCP(rename={EMAIL: "mail_out"})
    monkeypatch.setattr(mcp_client, "open_client", fake.open_client)
    check = check_mcp(settings)
    assert not check.ok and "'send_email'" in check.detail
    with pytest.raises(DeliveryError, match="'send_email'"):
        deliver(settings, RUN)
    assert fake.calls == []


@pytest.mark.parametrize(
    ("field", "key", "value", "message"),
    [
        ("args_map", "content", "body", "no input"),
        ("args_map", "tab_id", "tab", "no input"),
        ("result_map", "doc_url", "link", "no output"),
    ],
)
def test_doctor_reports_incompatible_mapping(
    settings: Settings, field: str, key: str, value: str, message: str
) -> None:
    getattr(settings.mcp.operations["append_doc"], field)[key] = value
    check = check_mcp(settings)
    assert not check.ok and message in check.detail


def test_adapter_rejects_wrong_types(settings: Settings) -> None:
    adapter = Adapter(settings.mcp)
    call = adapter.build("send_email", {"to": "a@example.com", "subject": "s", "body": "b"})

    async def check(sessions):
        adapter.check_call(call, sessions["email_docs"].tools)

    with pytest.raises(AdapterError, match="to: type"):
        mcp_client.run_with_servers(settings, ["email_docs"], check)


def test_server_down_keeps_run_validated(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_client, "open_client", real_open_client)
    settings.mcp.servers["email_docs"].url = "http://127.0.0.1:9/mcp"
    with pytest.raises(DeliveryError, match="cannot connect"):
        deliver(settings, RUN)
    saved = state(settings)
    assert saved.status == "validated" and saved.pending_step is None


def test_connect_timeout(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    import anyio

    @asynccontextmanager
    async def hang(*_):
        await anyio.sleep(5)
        yield

    monkeypatch.setattr(mcp_client, "open_client", hang)
    settings.mcp.servers["email_docs"].connect_timeout_seconds = 0.05
    check = check_mcp(settings)
    assert not check.ok and "timed out" in check.detail


def test_call_timeout_is_unknown(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    import anyio
    from mcp import Client

    async def slow(self, *args, **kwargs):
        await anyio.sleep(5)

    monkeypatch.setattr(Client, "call_tool", slow)
    settings.mcp.servers["email_docs"].call_timeout_seconds = 0.05
    with pytest.raises(DeliveryError, match="UNKNOWN_OUTCOME"):
        deliver(settings, RUN)
    assert state(settings).pending_step == "append_doc"


@pytest.mark.parametrize(
    "result",
    [
        CallToolResult(content=[TextContent(type="text", text="boom")], is_error=True),
        CallToolResult(content=[TextContent(type="text", text="not json")]),
    ],
)
def test_unrecognized_results_are_unknown(result: CallToolResult) -> None:
    with pytest.raises(mcp_client.ToolCallError) as exc:
        mcp_client.parse_result("tool", result)
    assert exc.value.unknown


def test_agent_mode(settings: Settings, fake_mcp: FakeMCP) -> None:
    settings.pulse.delivery.mode = "agent"
    result = deliver(settings, RUN)
    request = json.loads(result.request_path.read_text())
    assert [c["tool"] for c in request["calls"]] == [DOC, EMAIL]
    assert "test-token" not in result.request_path.read_text()
    assert fake_mcp.connections == 0
    with pytest.raises(DeliveryError, match="waiting for an agent"):
        deliver(settings, RUN)

    resolve(settings, RUN, "doc-only")
    assert not (out_dir(settings, RUN) / REQUEST_FILE).exists()
    result = deliver(settings, RUN)
    assert [c.tool for c in result.calls] == [EMAIL]
    assert resolve(settings, RUN, "done").status == "delivered"
