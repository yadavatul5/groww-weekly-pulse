"""Background pipeline jobs started from the frontend."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pulse.config import Settings, load_settings
from pulse.process.pii import mask_pii
from pulse.run import Window, local_date
from pulse.store.db import session
from pulse.store.themes import stored_window

STAGES = ("ingest", "analyze", "compose")


class Busy(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _ingest(settings: Settings, run_id: str) -> dict[str, Any]:
    from pulse.analysis.themes import run_window
    from pulse.ingest.pipeline import ingest

    cfg = settings.pulse.window
    with session(settings.db_path) as conn:
        span: Window = stored_window(conn, run_id) or run_window(
            run_id, cfg.weeks, local_date(timezone=cfg.timezone)
        )
    report = ingest(settings, span)
    if report.failed:
        errors = "; ".join(r.error or "unknown error" for r in report.sources.values())
        raise RuntimeError(f"Ingestion failed: {errors}")
    partial = any(r.status != "ok" for r in report.sources.values())
    return {
        "status": "partial" if partial else "ok",
        "fetched": report.fetched,
        "duplicates": report.processed.duplicates + report.stored.duplicates,
    }


def _analyze(settings: Settings, run_id: str) -> dict[str, Any]:
    from pulse.analysis.embed import SentenceTransformerEmbedder
    from pulse.analysis.themes import analyze

    analyze(settings, run_id, SentenceTransformerEmbedder(settings.pulse.analysis.embedding_model))
    return {}


def _compose(settings: Settings, run_id: str) -> dict[str, Any]:
    from pulse.compose.composer import compose
    from pulse.llm.client import build_client

    client = build_client(settings)
    try:
        compose(settings, run_id, client)
    finally:
        client.close()
    return {}


def record_ingest(settings: Settings, run_id: str, info: dict[str, Any]) -> None:
    with session(settings.db_path) as conn:
        row = conn.execute("SELECT manifest_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return
        manifest = json.loads(row[0]) if row[0] else {}
        manifest["ingest"] = info
        conn.execute(
            "UPDATE runs SET manifest_json = ? WHERE run_id = ?", (json.dumps(manifest), run_id)
        )


@dataclass
class Job:
    run_id: str
    stages: list[str]
    state: str = "running"  # running | done | failed
    stage: str | None = None
    completed: list[str] = field(default_factory=list)
    error: str | None = None
    started_at: str = field(default_factory=_now)
    finished_at: str | None = None


class JobRunner:
    """Runs one pipeline job at a time in a background thread."""

    def __init__(
        self,
        root: Path,
        handlers: dict[str, Callable[[Settings, str], dict[str, Any]]] | None = None,
    ) -> None:
        self.root = root
        self.handlers = handlers or {"ingest": _ingest, "analyze": _analyze, "compose": _compose}
        self.lock = threading.Lock()  # held while any write operation runs
        self.job: Job | None = None
        self.thread: threading.Thread | None = None

    def snapshot(self) -> dict[str, Any] | None:
        return asdict(self.job) if self.job else None

    def start(self, run_id: str, stages: list[str]) -> dict[str, Any]:
        if not self.lock.acquire(blocking=False):
            raise Busy("Another pipeline operation is already running.")
        job = Job(run_id, stages, stage=stages[0])
        self.job = job
        self.thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        self.thread.start()
        return asdict(job)

    def _run(self, job: Job) -> None:
        try:
            settings = load_settings(self.root)
            ingested: dict[str, Any] | None = None
            for stage in job.stages:
                job.stage = stage
                info = self.handlers[stage](settings, job.run_id)
                if stage == "ingest":
                    ingested = info
                if stage == "analyze" and ingested:
                    record_ingest(settings, job.run_id, ingested)
                job.completed.append(stage)
            job.state = "done"
        except Exception as exc:  # surfaced to the user on the Pipeline page
            job.error = mask_pii(str(exc) or type(exc).__name__)
            job.state = "failed"
        finally:
            job.finished_at = _now()
            self.lock.release()
