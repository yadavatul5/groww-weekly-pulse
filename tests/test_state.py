from __future__ import annotations

import io
import json
import shutil
import sqlite3
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from compose_helpers import RUN, FakeLLM, seed_run
from conftest import REPO_ROOT
from typer.testing import CliRunner

from pulse import state
from pulse.cli import app
from pulse.compose.composer import compose
from pulse.deliver.deliver import DeliveryError, deliver, resolve
from pulse.state import LOCK_ASSET, StateError

runner = CliRunner()


class FakeStore:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        directory.mkdir()
        self.fail_upload = False

    def assets(self) -> list[str]:
        return sorted(p.name for p in self.dir.iterdir())

    def upload(self, path: Path) -> None:
        if self.fail_upload and path.name != LOCK_ASSET:
            raise StateError("upload failed")
        target = self.dir / path.name
        if target.exists():
            raise StateError("asset exists")
        shutil.copy(path, target)

    def download(self, name: str, target: Path) -> None:
        shutil.copy(self.dir / name, target)

    def delete(self, name: str) -> None:
        (self.dir / name).unlink(missing_ok=True)

    def remote_run(self, tmp: Path) -> tuple:
        out = tmp / "remote"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir()
        state.unpack(self.dir / state.latest(self), out)
        conn = sqlite3.connect(out / "data" / "pulse.db")
        try:
            return conn.execute(
                "SELECT status, pending_step, message_id FROM runs WHERE run_id = ?", (RUN,)
            ).fetchone()
        finally:
            conn.close()


@pytest.fixture
def store(tmp_path_factory, monkeypatch) -> FakeStore:
    fake = FakeStore(tmp_path_factory.mktemp("gh") / "assets")
    monkeypatch.setattr(state, "github_repo", lambda root: "me/pulse")
    monkeypatch.setattr(state, "open_store", lambda root, create=False: fake)
    return fake


@pytest.fixture
def composed(project: Path):
    settings = seed_run(project)
    compose(settings, RUN, FakeLLM())
    return settings


def test_round_trip_keeps_two_snapshots(composed, store) -> None:
    root = composed.root
    first = state.push_local(root, init=True)
    with pytest.raises(StateError, match="already exists"):
        state.push_local(root, init=True)
    state.push_local(root)
    third = state.push_local(root)
    assert first not in store.assets() and len(store.assets()) == 2

    (root / "out" / RUN / "pulse.md").write_text("changed")
    assert state.pull(root, store) == third
    assert (root / "out" / RUN / "pulse.md").read_text() != "changed"
    assert (root / "data" / "backup" / "out" / RUN / "pulse.md").read_text() == "changed"


def test_unsafe_snapshot_is_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo("config/pulse.yaml")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(StateError, match="unexpected entry"):
        state.unpack(archive, tmp_path / "x")


def test_lock_is_exclusive_and_expires(store) -> None:
    with state.locked(store):
        second = state.locked(store)
        with pytest.raises(StateError, match="another pulse run"):
            second.__enter__()
    assert LOCK_ASSET not in store.assets()
    expired = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    (store.dir / LOCK_ASSET).write_text(json.dumps({"owner": "x", "expires": expired}))
    with state.locked(store):
        pass
    assert LOCK_ASSET not in store.assets()


def test_local_delivery_is_saved_remotely(composed, store, tmp_path) -> None:
    state.push_local(composed.root, init=True)
    assert deliver(composed, RUN).delivered
    assert store.remote_run(tmp_path) == ("delivered", None, "msg-1")
    assert LOCK_ASSET not in store.assets()


def test_stale_local_state_cannot_deliver(composed, store, fake_mcp) -> None:
    state.push_local(composed.root, init=True)
    (composed.root / "data" / state.BASE_FILE).write_text("state-00000000.tar.gz")
    with pytest.raises(DeliveryError, match="pulse state pull"):
        deliver(composed, RUN)
    with pytest.raises(DeliveryError, match="pulse state pull"):
        resolve(composed, RUN, "retry")
    assert deliver(composed, RUN, dry_run=True).calls
    assert fake_mcp.calls == []


def test_pending_step_is_remote_before_the_call(composed, store, fake_mcp, tmp_path) -> None:
    state.push_local(composed.root, init=True)
    seen = []
    original = fake_mcp._handle

    def spy(tool, args, payload):
        seen.append(store.remote_run(tmp_path)[1])
        return original(tool, args, payload)

    fake_mcp._handle = spy
    deliver(composed, RUN)
    assert seen == ["append_doc", "send_email"]


def test_failed_checkpoint_sends_nothing(composed, store, fake_mcp) -> None:
    state.push_local(composed.root, init=True)
    store.fail_upload = True
    with pytest.raises(DeliveryError):
        deliver(composed, RUN)
    assert fake_mcp.calls == []
    assert LOCK_ASSET not in store.assets()


def test_shared_run_restores_and_saves(composed, store, fake_mcp, monkeypatch, tmp_path) -> None:
    root = composed.root
    state.push_local(root, init=True)
    shutil.rmtree(root / "out")
    (root / "data" / "pulse.db").unlink()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    dry = runner.invoke(app, ["run", "--run", RUN, "--shared-state", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert store.remote_run(tmp_path)[0] == "validated"

    result = runner.invoke(app, ["run", "--run", RUN, "--shared-state"])
    assert result.exit_code == 0, result.output
    assert store.remote_run(tmp_path) == ("delivered", None, "msg-1")
    assert fake_mcp.tools_called == ["append_to_google_doc", "send_email"]


def test_failed_shared_run_still_saves(composed, store, fake_mcp, monkeypatch, tmp_path) -> None:
    state.push_local(composed.root, init=True)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    fake_mcp.failures["send_email"] = ["UNKNOWN_OUTCOME"]
    result = runner.invoke(app, ["run", "--run", RUN, "--shared-state"])
    assert result.exit_code == 1
    assert store.remote_run(tmp_path)[1] == "send_email"

    result = runner.invoke(app, ["run", "--run", RUN, "--shared-state", "--resolve", "retry"])
    assert result.exit_code == 0, result.output
    assert store.remote_run(tmp_path)[0] == "delivered"


def test_shared_state_flag_is_for_actions(project: Path, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert runner.invoke(app, ["run", "--shared-state"]).exit_code == 2


def test_state_cli(composed, store) -> None:
    assert runner.invoke(app, ["state", "push", "--init"]).exit_code == 0
    assert "In sync." in runner.invoke(app, ["state", "status"]).output
    assert runner.invoke(app, ["state", "pull"]).exit_code == 0


def test_public_repository_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(state.GitHubStore, "_api", lambda self, path: {"private": False})
    with pytest.raises(StateError, match="not private"):
        state.GitHubStore("me/pulse")


def test_workflow_schedule() -> None:
    workflow = yaml.safe_load((REPO_ROOT / state.WORKFLOW).read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert triggers["schedule"] == [{"cron": "30 3 * * 1"}]
    assert workflow["concurrency"]["cancel-in-progress"] is False
