from __future__ import annotations

import threading
from pathlib import Path

import pytest
from analysis_helpers import review
from compose_helpers import RUN, FakeLLM, seed_run
from starlette.testclient import TestClient

from pulse.compose.composer import compose
from pulse.config import load_settings
from pulse.run import local_date
from pulse.store.db import session
from pulse.web import views
from pulse.web.app import create_app
from pulse.web.jobs import JobRunner


def client_for(root: Path, runner: JobRunner | None = None) -> TestClient:
    return TestClient(
        create_app(root, runner), base_url="http://127.0.0.1", headers={"x-pulse-client": "1"}
    )


@pytest.fixture
def composed(project: Path):
    settings = seed_run(project)
    compose(settings, RUN, FakeLLM())
    return settings


def test_empty_project(project: Path) -> None:
    client = client_for(project)
    data = client.get("/api/runs").json()
    assert data["runs"] == []
    pipeline = client.get(f"/api/runs/{data['current']}/pipeline").json()
    assert pipeline["exists"] is False
    assert pipeline["next_stage"] == "ingest"
    assert client.get(f"/api/runs/{RUN}").status_code == 404
    assert client.get("/api/runs/nope").status_code == 400


def test_run_detail_hides_review_keys(composed) -> None:
    client = client_for(composed.root)
    response = client.get(f"/api/runs/{RUN}")
    assert response.status_code == 200
    assert "review_key" not in response.text
    data = response.json()
    assert data["status"] == "validated"
    assert data["validation"]["passed"] is True
    assert len(data["note"]["quotes"]) == 3
    assert data["note"]["themes"][0]["id"]
    assert data["delivery"]["doc"] == "pending"
    assert "test-key" not in response.text and "test-token" not in response.text


def test_themes_and_trends(composed) -> None:
    client = client_for(composed.root)
    themes = client.get(f"/api/runs/{RUN}/themes").json()
    assert [t["in_pulse"] for t in themes["themes"][:3]] == [True, True, True]
    first = themes["themes"][0]["id"]
    detail = client.get(f"/api/runs/{RUN}/themes/{first}")
    assert "review_key" not in detail.text
    body = detail.json()
    assert len(body["volume"]) == 12
    assert body["volume"][-1]["week"] == "W52"
    assert body["samples"]
    assert client.get(f"/api/runs/{RUN}/themes/missing").status_code == 404
    trends = client.get(f"/api/runs/{RUN}/trends").json()
    assert len(trends["series"]) == 3
    assert all(len(s["shares"]) == len(trends["weeks"]) for s in trends["series"])


def test_theme_samples_skip_pii(project: Path) -> None:
    leaky = review("leaky", "My withdrawal is stuck for days, call me on 9876543210 please")
    flagged = review("flagged", "Withdrawal pending again and nobody helps with this", pii=True)
    settings = seed_run(project)
    theme_id = client_for(project).get(f"/api/runs/{RUN}/themes").json()["themes"][0]["id"]
    seed_run(project, [(leaky, theme_id), (flagged, theme_id)])
    detail = views.theme_detail(settings, RUN, theme_id)
    texts = [s["text"] for s in detail["samples"]]
    assert leaky.text not in texts and flagged.text not in texts


def test_delivery_and_dry_run(composed, fake_mcp) -> None:
    client = client_for(composed.root)
    dry = client.get(f"/api/runs/{RUN}/dry-run").json()
    assert [c["operation"] for c in dry["calls"]] == ["append_doc", "send_email"]
    assert fake_mcp.tools_called == []

    assert client.post(f"/api/runs/{RUN}/deliver").json()["delivered"] is True
    detail = client.get(f"/api/runs/{RUN}").json()
    assert detail["status"] == "delivered"
    assert detail["delivery"]["email"] == "done"
    assert client.get(f"/api/runs/{RUN}/pipeline").json()["next_stage"] is None


def test_resolve_pending_step(composed) -> None:
    with session(composed.db_path) as conn:
        conn.execute("UPDATE runs SET pending_step = 'append_doc' WHERE run_id = ?", (RUN,))
    client = client_for(composed.root)
    assert client.get(f"/api/runs/{RUN}").json()["delivery"]["doc"] == "unknown"
    assert client.post(f"/api/runs/{RUN}/deliver").status_code == 409
    assert client.post(f"/api/runs/{RUN}/resolve", json={"resolution": "x"}).status_code == 400
    assert client.post(f"/api/runs/{RUN}/resolve", json={"resolution": "retry"}).status_code == 200
    assert client.get(f"/api/runs/{RUN}").json()["delivery"]["pending_step"] is None


def test_resume_job(project: Path) -> None:
    seed_run(project)
    calls: list[str] = []

    def fake_compose(settings, run_id):
        calls.append("compose")
        compose(settings, run_id, FakeLLM())
        return {}

    runner = JobRunner(project, {"compose": fake_compose})
    client = client_for(project, runner)
    response = client.post("/api/jobs", json={"mode": "resume", "run_id": RUN})
    assert response.status_code == 202
    runner.thread.join(10)
    assert calls == ["compose"]
    assert client.get("/api/jobs").json()["job"]["state"] == "done"
    assert client.post("/api/jobs", json={"mode": "resume", "run_id": RUN}).status_code == 409


def test_job_failure_and_exclusivity(project: Path, monkeypatch) -> None:
    seed_run(project)
    monkeypatch.setattr(views, "current_run_id", lambda settings: RUN)
    gate = threading.Event()

    def ingest(settings, run_id):
        gate.wait(10)
        return {"status": "ok", "duplicates": 3}

    def broken(settings, run_id):
        raise RuntimeError("model unavailable")

    runner = JobRunner(project, {"ingest": ingest, "analyze": lambda s, r: {}, "compose": broken})
    client = client_for(project, runner)
    assert client.post("/api/jobs", json={"mode": "run"}).status_code == 202
    assert client.post("/api/jobs", json={"mode": "run"}).status_code == 409
    assert client.put("/api/settings", json={"weeks": 10}).status_code == 409
    gate.set()
    runner.thread.join(10)
    pipeline = client.get(f"/api/runs/{RUN}/pipeline").json()
    assert pipeline["job"]["state"] == "failed"
    assert pipeline["job"]["stage"] == "compose"
    assert pipeline["ingest"]["duplicates"] == 3


def test_cannot_rerun_delivered_week(composed, monkeypatch) -> None:
    client = client_for(composed.root)
    client.post(f"/api/runs/{RUN}/deliver")
    monkeypatch.setattr(views, "current_run_id", lambda settings: RUN)
    assert client.post("/api/jobs", json={"mode": "run"}).status_code == 409


def test_settings_window(project: Path) -> None:
    client = client_for(project)
    assert client.get("/api/settings").json()["weeks"] == 12
    assert client.put("/api/settings", json={"weeks": 7}).status_code == 400
    assert client.put("/api/settings", json={"weeks": 9}).json()["weeks"] == 9
    assert load_settings(project).pulse.window.weeks == 9
    assert "# 8–12 allowed" in (project / "config" / "pulse.yaml").read_text()


def test_import(project: Path) -> None:
    client = client_for(project)
    today = local_date().isoformat()
    csv = (
        "source_review_id,rating,text,date\n"
        f"a1,1,The withdrawal has been pending for three days and support is silent,{today}\n"
    )
    result = client.post("/api/import?filename=x.csv", content=csv).json()
    assert result["inserted"] == 1
    assert client.post("/api/import?filename=x.txt", content=csv).status_code == 400
    assert client.post("/api/import?filename=x.csv", content="foo,bar\n1,2\n").status_code == 400


def test_health(project: Path) -> None:
    client = client_for(project)
    checks = client.get("/api/health").json()["checks"]
    assert [c["name"] for c in checks] == ["config", "database", "llm"]
    assert client.get("/api/health/delivery").json()["ok"] is True


def test_rejects_foreign_requests(project: Path) -> None:
    app = create_app(project)
    assert TestClient(app, base_url="http://evil.example").get("/api/runs").status_code == 403
    plain = TestClient(app, base_url="http://127.0.0.1")
    assert plain.post(f"/api/runs/{RUN}/deliver").status_code == 403
    foreign = {"x-pulse-client": "1", "origin": "https://evil.example"}
    assert plain.post(f"/api/runs/{RUN}/deliver", headers=foreign).status_code == 403


def test_serves_frontend(project: Path) -> None:
    client = client_for(project)
    assert client.get("/").status_code == 503
    dist = project / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>")
    (dist / "assets" / "a.js").write_text("1")
    assert client.get("/themes").text == "<html>app</html>"
    assert client.get("/assets/a.js").text == "1"
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/unknown").status_code == 404
