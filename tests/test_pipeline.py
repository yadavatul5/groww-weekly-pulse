from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from analysis_helpers import NullEmbedder, review
from compose_helpers import RUN, SPAN, FakeLLM, fixture_reviews
from typer.testing import CliRunner

from pulse import pipeline
from pulse.analysis.themes import analyze
from pulse.cli import app
from pulse.compose.composer import compose
from pulse.config import load_settings
from pulse.ingest.base import SourceResult
from pulse.ingest.pipeline import ingest
from pulse.llm.client import LLMError
from pulse.models import RawReview
from pulse.pipeline import Handlers, PipelineError, run_pipeline
from pulse.process.pii import detect_pii
from pulse.retention import prune
from pulse.run import completed_run_id
from pulse.store.db import session
from pulse.store.reviews import load_reviews, upsert_reviews
from pulse.web import views

runner = CliRunner()
REQUIRED = ("run_id", "window", "sources", "counts", "themes", "analysis", "llm", "validation")


class FakeSource:
    name = "play_store"

    def __init__(self, status: str = "ok") -> None:
        self.status = status
        self.calls = 0

    def fetch(self, since: date, until: date) -> SourceResult:
        self.calls += 1
        if self.status == "failed":
            return SourceResult(status="failed", error="Play Store request failed (TimeoutError)")
        reviews = [
            RawReview(
                source="play_store",
                source_review_id=r.review_key,
                rating=r.rating,
                text=r.text,
                date=until - timedelta(days=(i * 5) % 80),
            )
            for i, (r, _) in enumerate(fixture_reviews())
        ]
        return SourceResult(reviews=reviews, status=self.status)  # type: ignore[arg-type]


def handlers(source: FakeSource | None = None, llm: FakeLLM | None = None) -> Handlers:
    source = source or FakeSource()
    return Handlers(
        ingest=lambda s, span: ingest(s, span, [source]),
        analyze=lambda s, rid: analyze(s, rid, NullEmbedder()),
        compose=lambda s, rid: compose(s, rid, llm or FakeLLM()),
    )


def status(settings) -> str:
    with session(settings.db_path) as conn:
        return conn.execute("SELECT status FROM runs WHERE run_id = ?", (RUN,)).fetchone()[0]


def manifest(project: Path) -> dict:
    return json.loads((project / "out" / RUN / "manifest.json").read_text())


def test_completed_run_id() -> None:
    assert completed_run_id(date(2026, 12, 28)) == "2026-W52"
    assert completed_run_id(date(2027, 1, 3)) == "2026-W52"
    assert completed_run_id(date(2027, 1, 4)) == "2026-W53"
    assert completed_run_id(date(2027, 1, 11)) == "2027-W01"


def test_dry_run_end_to_end(project: Path, fake_mcp, monkeypatch) -> None:
    fake = handlers()
    monkeypatch.setattr(pipeline, "Handlers", lambda: fake)
    result = runner.invoke(app, ["run", "--run", RUN, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "2 MCP call(s) would be made" in result.output
    assert (project / "out" / RUN / "pulse.md").is_file()
    data = manifest(project)
    for key in (*REQUIRED, "evals"):
        assert key in data, key
    assert data["window"] == {"start": SPAN.start.isoformat(), "end": SPAN.end.isoformat()}
    assert data["validation"]["passed"] is True
    assert fake_mcp.calls == []


def test_full_run_delivers_once(project: Path, fake_mcp) -> None:
    settings = load_settings(project)
    result = run_pipeline(settings, RUN, handlers=handlers())
    assert result.completed == list(pipeline.STAGES)
    assert status(settings) == "delivered"
    assert manifest(project)["delivery"]["message_id"] == "msg-1"

    again = run_pipeline(settings, RUN, handlers=handlers())
    assert again.already_delivered
    assert fake_mcp.tools_called == ["append_to_google_doc", "send_email"]


def test_logs_hold_no_review_text_or_pii(project: Path) -> None:
    settings = load_settings(project)
    run_pipeline(settings, RUN, handlers=handlers())
    log = (project / "logs" / f"{RUN}.jsonl").read_text()
    events = [json.loads(line)["event"] for line in log.splitlines()]
    assert events[0] == "run_started" and events[-1] == "run_finished"
    for r, _ in fixture_reviews():
        assert r.text not in log
    assert not detect_pii(log).pii_flag


def test_ingest_failure_stops_the_run(project: Path, fake_mcp) -> None:
    settings = load_settings(project)
    with pytest.raises(PipelineError) as err:
        run_pipeline(settings, RUN, handlers=handlers(FakeSource("failed")))
    assert err.value.stage == "ingest"
    assert "TimeoutError" in err.value.failure.read_text()
    assert status(settings) == "failed"
    assert fake_mcp.calls == []
    view = views.pipeline_view(settings, RUN)
    assert view["stages"]["ingest"] == "failed" and view["next_stage"] == "ingest"

    run_pipeline(settings, RUN, handlers=handlers())
    assert status(settings) == "delivered"
    assert "failure" not in manifest(project)
    assert not (project / "out" / RUN / "failure.md").exists()


def test_short_history_fails_ingest(project: Path) -> None:
    settings = load_settings(project)

    class Short(FakeSource):
        def fetch(self, since, until):
            result = super().fetch(since, until)
            result.reviews = [r.model_copy(update={"date": until}) for r in result.reviews]
            return result

    with pytest.raises(PipelineError, match="cover only 1 weeks"):
        run_pipeline(settings, RUN, handlers=handlers(Short()))


def test_analyze_failure_resumes_at_analyze(project: Path, fake_mcp) -> None:
    settings = load_settings(project)
    source = FakeSource()
    broken = handlers(source)

    def fail(s, rid):
        raise RuntimeError("invalid config in themes.yaml")

    broken.analyze = fail
    with pytest.raises(PipelineError, match="analyze failed"):
        run_pipeline(settings, RUN, handlers=broken)
    assert views.pipeline_view(settings, RUN)["stages"]["analyze"] == "failed"

    result = run_pipeline(settings, RUN, handlers=handlers(source))
    assert result.skipped == ["ingest"] and source.calls == 1


def test_compose_failure_keeps_details_and_resumes(project: Path, fake_mcp) -> None:
    settings = load_settings(project)
    llm = FakeLLM({"QuotePicks": [LLMError("invalid API key")]})
    with pytest.raises(PipelineError) as err:
        run_pipeline(settings, RUN, handlers=handlers(llm=llm))
    assert err.value.stage == "compose"
    assert "Attempts:" in err.value.failure.read_text()
    assert fake_mcp.calls == []

    result = run_pipeline(settings, RUN, handlers=handlers())
    assert result.skipped == ["ingest", "analyze"]


def test_crash_during_compose_resumes(project: Path) -> None:
    settings = load_settings(project)
    crashing = handlers()

    def crash(s, rid):
        raise KeyboardInterrupt

    crashing.compose = crash
    with pytest.raises(KeyboardInterrupt):
        run_pipeline(settings, RUN, handlers=crashing)
    assert run_pipeline(settings, RUN, handlers=handlers()).completed == ["compose", "deliver"]


def test_delivery_failure_stays_validated(project: Path, fake_mcp) -> None:
    settings = load_settings(project)
    fake_mcp.failures["send_email"] = ["RATE_LIMITED"]
    with pytest.raises(PipelineError) as err:
        run_pipeline(settings, RUN, handlers=handlers())
    assert err.value.stage == "deliver"
    assert status(settings) == "validated"
    assert views.pipeline_view(settings, RUN)["stages"]["deliver"] == "failed"

    result = run_pipeline(settings, RUN, handlers=handlers())
    assert result.completed == ["deliver"]
    assert fake_mcp.tools_called.count("append_to_google_doc") == 1


def test_unknown_outcome_blocks_reruns(project: Path, fake_mcp) -> None:
    settings = load_settings(project)
    fake_mcp.failures["append_to_google_doc"] = ["UNKNOWN_OUTCOME"]
    for _ in range(2):
        with pytest.raises(PipelineError, match="--resolve"):
            run_pipeline(settings, RUN, handlers=handlers())
    assert fake_mcp.tools_called == ["append_to_google_doc"]


def test_cli_failure_exits_nonzero(project: Path, monkeypatch) -> None:
    fake = handlers(FakeSource("failed"))
    monkeypatch.setattr(pipeline, "Handlers", lambda: fake)
    result = runner.invoke(app, ["run", "--run", RUN])
    assert result.exit_code == 1
    assert "failure.md" in result.output


def test_prune(project: Path) -> None:
    settings = load_settings(project)
    today = date(2026, 12, 28)
    old = review("old", "An old review about the app being slow today", day=date(2026, 8, 1))
    new = review("new", "A new review about the app being slow today", day=date(2026, 12, 1))
    with session(settings.db_path) as conn:
        upsert_reviews(conn, [old, new])
        conn.execute("INSERT INTO review_themes VALUES ('2026-W31', 'old', 'other', 0.1)")
        conn.execute("INSERT INTO embeddings VALUES ('old', 'm', 'h', 1, x'00')")
    for rid in ("2026-W31", RUN):
        (project / "out" / rid).mkdir(parents=True)
        (project / "logs").mkdir(exist_ok=True)
        (project / "logs" / f"{rid}.jsonl").write_text("{}\n")

    result = prune(settings, today)
    assert (result.reviews, result.outputs, result.logs) == (1, 1, 1)
    with session(settings.db_path) as conn:
        assert [r.review_key for r in load_reviews(conn)] == ["new"]
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM review_themes").fetchone()[0] == 0
    assert (project / "out" / RUN).is_dir()
    assert runner.invoke(app, ["prune"]).exit_code == 0
