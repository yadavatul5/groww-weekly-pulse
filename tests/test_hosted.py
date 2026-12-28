from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from analysis_helpers import review
from compose_helpers import RUN, FakeLLM, fixture_reviews, seed_run
from conftest import REPO_ROOT
from starlette.testclient import TestClient
from test_state import FakeStore
from test_web import client_for
from typer.testing import CliRunner

from pulse import state
from pulse.cli import app
from pulse.compose.composer import FAILURE_FILE, compose, out_dir
from pulse.config import load_settings
from pulse.store.db import session
from pulse.web import hosted, views

HOST = "pulse.onrender.com"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("PORT", "PULSE_ALLOWED_HOSTS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PULSE_READONLY", "1")
    monkeypatch.setenv("PULSE_GITHUB_REPO", "me/pulse")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("RENDER_EXTERNAL_HOSTNAME", HOST)


@pytest.fixture
def source(project: Path):
    settings = seed_run(project)
    compose(settings, RUN, FakeLLM())
    with session(settings.db_path) as conn:
        conn.execute("UPDATE runs SET doc_id = 'stored-doc-id' WHERE run_id = ?", (RUN,))
    return settings


@pytest.fixture
def store(tmp_path_factory, source) -> FakeStore:
    fake = FakeStore(tmp_path_factory.mktemp("gh") / "assets")
    state.push(source.root, fake)
    return fake


@pytest.fixture
def root(tmp_path_factory, env) -> Path:
    target = tmp_path_factory.mktemp("hosted")
    shutil.copytree(REPO_ROOT / "config", target / "config")
    (target / state.WORKFLOW).parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / state.WORKFLOW, target / state.WORKFLOW)
    return target


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def serve(root: Path, store: FakeStore, clock: Clock | None = None):
    snapshot = hosted.Snapshot(load_settings(root), store, clock or Clock())
    snapshot.load()
    client = TestClient(
        hosted.create_hosted_app(snapshot, hosted.load_config().hosts),
        base_url=f"https://{HOST}",
    )
    return snapshot, client


def _strip(value):
    if isinstance(value, dict):
        return {k: None if k in ("recipient", "doc_url") else _strip(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def read_paths(theme: str) -> list[str]:
    base = f"/api/runs/{RUN}"
    return [
        "/api/runs",
        base,
        f"{base}/themes",
        f"{base}/themes/{theme}",
        f"{base}/trends",
        f"{base}/pipeline",
        "/api/settings",
    ]


def test_reads_match_local_mode(source, root, store) -> None:
    _, client = serve(root, store)
    local = client_for(source.root)
    theme = client.get(f"/api/runs/{RUN}/themes").json()["themes"][0]["id"]
    for path in read_paths(theme):
        body = client.get(path).json()
        if path == "/api/runs":
            assert body.pop("read_only") is True
        expected = _strip(local.get(path).json())
        if "scheduler" in expected:
            assert body["scheduler"]["url"].startswith("https://github.com/me/pulse/")
            expected["scheduler"] = body["scheduler"]
        assert body == expected, path
    assert client.get("/api/runs/nope").status_code == 400
    assert client.get(f"/api/runs/{RUN}/themes/missing").status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/jobs"),
        ("POST", "/api/jobs"),
        ("GET", f"/api/runs/{RUN}/dry-run"),
        ("POST", f"/api/runs/{RUN}/deliver"),
        ("POST", f"/api/runs/{RUN}/resolve"),
        ("GET", "/api/health"),
        ("GET", "/api/health/delivery"),
        ("PUT", "/api/settings"),
        ("POST", "/api/import?filename=x.csv"),
        ("POST", "/api/state/pull"),
        ("DELETE", "/api/runs"),
        ("GET", "/api"),
    ],
)
def test_write_endpoints_are_missing(root, store, method, path) -> None:
    _, client = serve(root, store)
    response = client.request(method, path, headers={"x-pulse-client": "1"})
    assert response.status_code == 404


def test_startup_requires_a_repository(root, monkeypatch) -> None:
    monkeypatch.setenv("PULSE_ROOT", str(root))
    monkeypatch.delenv("PULSE_GITHUB_REPO")
    result = CliRunner().invoke(app, ["serve"])
    assert result.exit_code == 1
    assert "PULSE_GITHUB_REPO" in result.output


def public_store(handler) -> hosted.PublicStore:
    return hosted.PublicStore("me/pulse", httpx.Client(transport=httpx.MockTransport(handler)))


def test_public_store_reads_anonymously(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        if request.url.host == "api.github.com":
            assets = [
                {"name": "state-00000001.tar.gz", "state": "uploaded"},
                {"name": "state-00000002.tar.gz", "state": "starter"},
            ]
            return httpx.Response(200, json={"assets": assets})
        assert request.url.path.endswith("/pulse-state/state-00000001.tar.gz")
        return httpx.Response(200, content=b"snapshot")

    store = public_store(handler)
    assert state.latest(store) == "state-00000001.tar.gz"
    store.download("state-00000001.tar.gz", tmp_path / "s")
    assert (tmp_path / "s").read_bytes() == b"snapshot"


def test_public_store_survives_rate_limits() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return httpx.Response(403)
        link = "/me/pulse/releases/download/pulse-state/state-00000003.tar.gz"
        return httpx.Response(200, text=f'<a href="{link}">x</a>')

    assert state.latest(public_store(handler)) == "state-00000003.tar.gz"


def test_public_store_reports_missing_release() -> None:
    with pytest.raises(state.StateError, match="public"):
        public_store(lambda request: httpx.Response(404)).assets()


def test_serve_binds_publicly(root, store, monkeypatch) -> None:
    import uvicorn

    calls = []
    monkeypatch.setenv("PULSE_ROOT", str(root))
    monkeypatch.setenv("PORT", "12345")
    monkeypatch.setattr(hosted, "PublicStore", lambda repo: store)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.append(kw))
    assert CliRunner().invoke(app, ["serve"]).exit_code == 0
    assert calls[0]["host"] == "0.0.0.0"
    assert calls[0]["port"] == 12345
    assert calls[0]["workers"] == 1
    assert state.local_base(root) == state.latest(store)


def test_host_allowlist(root, store, monkeypatch) -> None:
    monkeypatch.setenv("PULSE_ALLOWED_HOSTS", "pulse.example.com, other.example.com")
    _, client = serve(root, store)
    assert client.get("/api/runs", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/api/runs", headers={"host": "localhost"}).status_code == 403
    assert client.get("/api/runs", headers={"host": "pulse.example.com"}).status_code == 200
    assert client.get("/api/runs", headers={"host": f"{HOST}:443"}).status_code == 200


def test_refresh_loads_newer_snapshot(source, root, store) -> None:
    clock = Clock()
    snapshot, client = serve(root, store, clock)
    assert client.get(f"/api/runs/{RUN}").json()["status"] == "validated"
    with session(source.db_path) as conn:
        conn.execute("UPDATE runs SET status = 'delivered' WHERE run_id = ?", (RUN,))
    newer = state.push(source.root, store)

    clock.now = hosted.REFRESH_SECONDS - 1
    client.get("/api/runs")
    assert snapshot.refresher is None

    clock.now = hosted.REFRESH_SECONDS
    client.get("/healthz")
    assert snapshot.refresher is None
    client.get("/api/runs")
    snapshot.refresher.join(10)
    assert snapshot.name == newer
    assert client.get(f"/api/runs/{RUN}").json()["status"] == "delivered"


def test_failed_refresh_keeps_current_data(source, root, store, caplog) -> None:
    snapshot, client = serve(root, store)
    before = snapshot.name
    newer = state.push(source.root, store)
    (store.dir / newer).write_bytes(b"broken")
    assert snapshot.refresh() is False
    assert "Snapshot refresh failed" in caplog.text
    assert snapshot.name == before
    assert client.get(f"/api/runs/{RUN}").status_code == 200


def test_never_writes_to_github(root, store) -> None:
    snapshot, _ = serve(root, store)
    with pytest.raises(state.StateError):
        snapshot.store.upload(root / "x")
    with pytest.raises(state.StateError):
        snapshot.store.delete("x")


def test_responses_hide_private_data(project, root, tmp_path_factory) -> None:
    theme = fixture_reviews()[0][1]
    flagged = review("flagged-key", "Withdrawal pending again and nobody helps", pii=True)
    settings = seed_run(project, [(flagged, theme)])
    compose(settings, RUN, FakeLLM())
    doc_id = settings.pulse.delivery.doc_id
    (out_dir(settings, RUN) / FAILURE_FILE).write_text(f"- could not append to {doc_id}\n")
    with session(settings.db_path) as conn:
        conn.execute("UPDATE runs SET message_id = 'msg-secret' WHERE run_id = ?", (RUN,))
    fake = FakeStore(tmp_path_factory.mktemp("gh2") / "assets")
    state.push(project, fake)
    _, client = serve(root, fake)

    hidden = [
        settings.pulse.delivery.email_to,
        doc_id,
        "docs.google.com",
        "msg-secret",
        "test-key",
        "test-token",
        "review_key",
        flagged.text,
        *(f'"{r.review_key}"' for r, _ in fixture_reviews()),
    ]
    themes = [t["id"] for t in client.get(f"/api/runs/{RUN}/themes").json()["themes"]]
    paths = read_paths(themes[0]) + [f"/api/runs/{RUN}/themes/{t}" for t in themes[1:]]
    for path in paths:
        text = client.get(path).text
        for value in hidden:
            assert value not in text, (path, value)
    settings_body = client.get("/api/settings").json()
    assert settings_body["recipient"] is None and settings_body["doc_url"] is None


def test_responses_are_cached(root, store, monkeypatch) -> None:
    calls = []
    original = views.trends

    def trends(settings, run_id):
        calls.append(run_id)
        return original(settings, run_id)

    monkeypatch.setattr(views, "trends", trends)
    _, client = serve(root, store)
    for _ in range(3):
        assert client.get(f"/api/runs/{RUN}/trends").status_code == 200
    assert calls == [RUN]


def test_healthz_and_headers(root, store, monkeypatch) -> None:
    dist = root / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>")
    (dist / "assets" / "a.js").write_text("1")
    snapshot, client = serve(root, store)
    monkeypatch.setattr(store, "assets", lambda: pytest.fail("healthz called GitHub"))

    started = time.monotonic()
    response = client.get("/healthz")
    assert response.status_code == 200 and time.monotonic() - started < 5

    page = client.get("/themes")
    assert page.text == "<html>app</html>"
    assert page.headers["x-robots-tag"] == "noindex"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert "max-age" in page.headers["strict-transport-security"]
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert "immutable" in client.get("/assets/a.js").headers["cache-control"]
    assert client.get("/api/runs").headers["cache-control"] == "no-store"

    (root / "data" / "pulse.db").unlink()
    assert client.get("/healthz").status_code == 503
    assert not (root / "data" / "pulse.db").exists()
    assert snapshot.name


def test_hosted_mode_skips_pipeline_code() -> None:
    code = (
        "import sys, pulse.cli, pulse.web.hosted, pulse.analysis.themes\n"
        "bad = [m for m in sys.modules if m.startswith(('pulse.deliver', 'pulse.ingest'))]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_local_mode_is_not_read_only(source) -> None:
    assert "read_only" not in client_for(source.root).get("/api/runs").json()
