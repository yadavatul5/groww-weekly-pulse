"""Run every pipeline stage for one week, resuming from the last completed stage."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pulse.compose.composer import (
    FAILURE_FILE,
    NOTE_FILE,
    ComposeError,
    RunData,
    load_run,
    out_dir,
    preview,
)
from pulse.compose.validate import ValidationReport
from pulse.config import OTHER_THEME, Settings
from pulse.deliver.deliver import DeliveryError, DeliveryResult
from pulse.process.pii import mask_pii
from pulse.run import Window, local_date, previous_run_id, week_start
from pulse.store.db import session
from pulse.store.delivery import DeliveryState, load_state
from pulse.store.reviews import load_reviews
from pulse.store.themes import load_themes, stored_window

MANIFEST_FILE = "manifest.json"
STAGES = ("ingest", "analyze", "compose", "deliver")
MIN_WEEKS_COVERED = 8


class PipelineError(RuntimeError):
    def __init__(self, stage: str, message: str, failure: Path | None = None) -> None:
        super().__init__(f"{stage} failed: {message}")
        self.stage = stage
        self.message = message
        self.failure = failure


@dataclass
class RunResult:
    run_id: str
    completed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    delivery: DeliveryResult | None = None
    manifest: Path | None = None
    already_delivered: bool = False


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _ingest(settings: Settings, span: Window):
    from pulse.ingest.pipeline import ingest

    return ingest(settings, span)


def _analyze(settings: Settings, run_id: str):
    from pulse.analysis.embed import SentenceTransformerEmbedder
    from pulse.analysis.themes import analyze

    return analyze(
        settings, run_id, SentenceTransformerEmbedder(settings.pulse.analysis.embedding_model)
    )


def _compose(settings: Settings, run_id: str):
    from pulse.compose.composer import compose
    from pulse.llm.client import build_client

    client = build_client(settings)
    try:
        return compose(settings, run_id, client)
    finally:
        client.close()


def _deliver(settings: Settings, run_id: str, dry_run: bool) -> DeliveryResult:
    from pulse.deliver.deliver import deliver

    return deliver(settings, run_id, dry_run=dry_run)


@dataclass
class Handlers:
    ingest: Callable[[Settings, Window], Any] = _ingest
    analyze: Callable[[Settings, str], Any] = _analyze
    compose: Callable[[Settings, str], Any] = _compose
    deliver: Callable[[Settings, str, bool], DeliveryResult] = _deliver


class RunLog:
    """Append-only JSON lines. Only stage events and masked errors are written."""

    def __init__(self, root: Path, run_id: str) -> None:
        self.path = root / "logs" / f"{run_id}.jsonl"
        self.run_id = run_id
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, level: str = "INFO", **fields: Any) -> None:
        record = {"time": _now(), "level": level, "run_id": self.run_id, "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _clean(message: str) -> str:
    return mask_pii(" ".join(message.split()))[:1000]


def read_manifest(settings: Settings, run_id: str) -> dict[str, Any]:
    with session(settings.db_path) as conn:
        row = conn.execute("SELECT manifest_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def update_manifest(
    settings: Settings,
    run_id: str,
    changes: dict[str, Any],
    *,
    status: str | None = None,
    drop: tuple[str, ...] = (),
) -> dict[str, Any]:
    with session(settings.db_path) as conn:
        row = conn.execute("SELECT manifest_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        manifest = json.loads(row[0]) if row and row[0] else {}
        for key in drop:
            manifest.pop(key, None)
        for key, value in changes.items():
            if key == "counts" and isinstance(manifest.get(key), dict):
                manifest[key] = {**manifest[key], **value}
            else:
                manifest[key] = value
        conn.execute(
            "UPDATE runs SET manifest_json = ?, status = COALESCE(?, status), updated_at = ? "
            "WHERE run_id = ?",
            (json.dumps(manifest), status, _now(), run_id),
        )
    return manifest


def write_manifest(settings: Settings, run_id: str) -> Path:
    directory = out_dir(settings, run_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / MANIFEST_FILE
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(read_manifest(settings, run_id), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)
    return path


def _state(settings: Settings, run_id: str) -> DeliveryState | None:
    with session(settings.db_path) as conn:
        return load_state(conn, run_id)


def _ensure_run(settings: Settings, run_id: str) -> Window:
    from pulse.analysis.themes import run_window

    cfg = settings.pulse.window
    with session(settings.db_path) as conn:
        span = stored_window(conn, run_id)
        if span is not None:
            return span
        span = run_window(run_id, cfg.weeks, local_date(timezone=cfg.timezone))
        manifest = {
            "run_id": run_id,
            "window": {"start": span.start.isoformat(), "end": span.end.isoformat()},
        }
        now = _now()
        conn.execute(
            """
            INSERT INTO runs (run_id, window_start, window_end, status, manifest_json,
                              created_at, updated_at)
            VALUES (?, ?, ?, 'running', ?, ?, ?)
            ON CONFLICT(run_id) DO UPDATE SET window_start = excluded.window_start,
              window_end = excluded.window_end, status = excluded.status,
              manifest_json = excluded.manifest_json, updated_at = excluded.updated_at
            """,
            (run_id, span.start.isoformat(), span.end.isoformat(), json.dumps(manifest), now, now),
        )
    return span


def _analysis(settings: Settings, run_id: str) -> RunData | None:
    try:
        return load_run(settings, run_id)
    except ComposeError:
        return None


def _valid_note(settings: Settings, run_id: str) -> ValidationReport | None:
    if not (out_dir(settings, run_id) / NOTE_FILE).is_file():
        return None
    try:
        _, report = preview(settings, run_id)
    except (ComposeError, ValueError):
        return None
    return report if report.passed else None


def _ingest_manifest(settings: Settings, run_id: str, span: Window, report: Any) -> dict:
    sources = {}
    for name, result in report.sources.items():
        entry: dict[str, Any] = {"fetched": len(result.reviews), "status": result.status}
        if result.earliest_date:
            entry["earliest_date"] = result.earliest_date.isoformat()
        if result.error:
            entry["error"] = _clean(result.error)
        sources[name] = entry
    if report.failed:
        update_manifest(settings, run_id, {"sources": sources})
        errors = "; ".join(e.get("error", "unknown error") for e in sources.values())
        raise RuntimeError(f"no source succeeded: {errors}")
    if report.fetched == 0:
        update_manifest(settings, run_id, {"sources": sources})
        raise RuntimeError(f"no reviews were fetched between {span.start} and {span.end}")

    with session(settings.db_path) as conn:
        stored = load_reviews(conn, span.start, span.end)
    weeks = {r.review_date.isocalendar()[:2] for r in stored}
    if len(weeks) < MIN_WEEKS_COVERED:
        update_manifest(settings, run_id, {"sources": sources})
        raise RuntimeError(
            f"reviews cover only {len(weeks)} weeks; at least {MIN_WEEKS_COVERED} are needed"
        )
    partial = any(r.status != "ok" for r in report.sources.values())
    return {
        "sources": sources,
        "counts": {
            "after_dedupe": len(stored),
            "pii_flagged": sum(r.pii_flag for r in stored),
        },
        "ingest": {
            "status": "partial" if partial else "ok",
            "fetched": report.fetched,
            "duplicates": report.processed.duplicates + report.stored.duplicates,
        },
    }


def _weekly_volume(data: RunData, monday) -> int:
    end = monday + timedelta(days=6)
    return sum(monday <= data.reviews[k].review_date <= end for k in data.assignments)


def scorecard(
    settings: Settings, data: RunData, report: ValidationReport, runtime: float
) -> dict[str, Any]:
    manifest = read_manifest(settings, data.run_id)
    passed = {c.name: c.passed for c in report.checks}
    negative = [k for k in data.assignments if (data.reviews[k].rating or 5) <= 2]
    other = sum(data.assignments[k] == OTHER_THEME for k in negative)

    with session(settings.db_path) as conn:
        previous = [
            t.theme_id
            for t in load_themes(conn, previous_run_id(data.run_id))
            if t.theme_id != OTHER_THEME
        ]
    current = [t.theme_id for t in data.themes]
    monday = week_start(data.run_id)
    this_week = _weekly_volume(data, monday)
    last_week = _weekly_volume(data, monday - timedelta(weeks=1))
    volume_change = round((this_week - last_week) / last_week * 100, 1) if last_week else None
    top3_changed = len(set(current[:3]) - set(previous[:3])) if previous else None
    other_share = round(other / len(negative), 3) if negative else 0.0

    alerts = []
    if other_share > 0.25:
        alerts.append("more than 25% of negative reviews are in Other")
    if volume_change is not None and abs(volume_change) > 50:
        alerts.append(f"weekly review volume changed by {volume_change:+}%")
    if top3_changed is not None and top3_changed >= 2:
        alerts.append(f"{top3_changed} of the top 3 themes changed since last week")
    if (manifest.get("ingest") or {}).get("status") == "partial":
        alerts.append("ingestion was partial")

    return {
        "gates": {
            "theme_count_le_7": passed.get("theme_count", False),
            "word_count": report.word_count,
            "verbatim_quotes": passed.get("verbatim_quotes", False),
            "pii_hits": 0 if passed.get("no_pii") else 1,
            "numbers_match": passed.get("numbers", False),
            "counts_3_3_3": passed.get("counts", False),
            "action_themes": passed.get("action_themes", False),
        },
        "quality": {
            "negative_other_share": other_share,
            "first_attempt_pass": (manifest.get("validation") or {}).get("attempts") == 1,
            "tokens": (manifest.get("llm") or {}).get("tokens"),
            "runtime_s": round(runtime, 1),
        },
        "drift": {
            "top3_changed_vs_last_week": top3_changed,
            "themes_changed_vs_last_week": len(set(current) ^ set(previous)) if previous else None,
            "review_volume_change_pct": volume_change,
        },
        "alerts": alerts,
    }


def _record_failure(
    settings: Settings, run_id: str, stage: str, message: str, log: RunLog
) -> PipelineError:
    directory = out_dir(settings, run_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / FAILURE_FILE
    state = _state(settings, run_id)
    compose_detail = stage == "compose" and path.is_file()
    if not compose_detail:
        path.write_text(
            f"# {stage.capitalize()} failed — {run_id}\n\n- {message}\n", encoding="utf-8"
        )
    status = None
    if stage != "deliver" and not (state and (state.doc_id or state.message_id)):
        status = "failed"
    update_manifest(
        settings, run_id, {"failure": {"stage": stage, "error": message, "time": _now()}},
        status=status,
    )  # fmt: skip
    write_manifest(settings, run_id)
    log.write("stage_failed", "ERROR", stage=stage, error=message)
    return PipelineError(stage, message, path)


def run_pipeline(
    settings: Settings,
    run_id: str,
    *,
    dry_run: bool = False,
    handlers: Handlers | None = None,
    echo: Callable[[str], None] = lambda _: None,
) -> RunResult:
    handlers = handlers or Handlers()
    week_start(run_id)
    started = time.monotonic()
    log = RunLog(settings.root, run_id)
    result = RunResult(run_id)
    log.write("run_started", dry_run=dry_run)

    state = _state(settings, run_id)
    if state and state.status == "delivered" and not state.pending_step:
        result.already_delivered = True
        result.skipped = list(STAGES)
        result.manifest = write_manifest(settings, run_id)
        log.write("run_skipped", reason="already delivered")
        echo(f"{run_id} was already delivered. Nothing to do.")
        return result

    span = _ensure_run(settings, run_id)
    failure = out_dir(settings, run_id) / FAILURE_FILE

    def stage(name: str, action: Callable[[], Any]) -> Any:
        echo(f"[{name}] {run_id}...")
        log.write("stage_started", stage=name)
        began = time.monotonic()
        failure.unlink(missing_ok=True)
        try:
            value = action()
        except Exception as exc:
            message = _clean(str(exc) or type(exc).__name__)
            raise _record_failure(settings, run_id, name, message, log) from exc
        result.completed.append(name)
        log.write("stage_completed", stage=name, seconds=round(time.monotonic() - began, 1))
        write_manifest(settings, run_id)
        return value

    state = _state(settings, run_id)
    assert state is not None
    delivering = bool(state.pending_step or state.doc_id or state.message_id)
    note = None if delivering else _valid_note(settings, run_id)
    if state.status != "validated":
        note = None

    if delivering or note is not None:
        result.skipped = ["ingest", "analyze", "compose"]
    else:
        update_manifest(settings, run_id, {}, status="running", drop=("failure",))
        manifest = read_manifest(settings, run_id)
        data = _analysis(settings, run_id)

        if data is not None or (manifest.get("ingest") or {}).get("status") in ("ok", "partial"):
            result.skipped.append("ingest")
        else:

            def do_ingest() -> None:
                report = handlers.ingest(settings, span)
                update_manifest(settings, run_id, _ingest_manifest(settings, run_id, span, report))

            stage("ingest", do_ingest)

        if data is not None:
            result.skipped.append("analyze")
        else:

            def do_analyze() -> None:
                handlers.analyze(settings, run_id)
                load_run(settings, run_id)

            stage("analyze", do_analyze)

        def do_compose() -> ValidationReport:
            handlers.compose(settings, run_id)
            checked = _valid_note(settings, run_id)
            if checked is None:
                raise ComposeError("the composed note did not pass validation")
            return checked

        note = stage("compose", do_compose)

    if note is not None:
        data = load_run(settings, run_id)
        evals = scorecard(settings, data, note, time.monotonic() - started)
        update_manifest(settings, run_id, {"evals": evals}, drop=("failure",))
        for alert in evals["alerts"]:
            log.write("drift_alert", "WARNING", alert=alert)
            echo(f"Warning: {alert}")
        write_manifest(settings, run_id)

    if dry_run:
        result.delivery = stage("deliver", lambda: handlers.deliver(settings, run_id, True))
        result.completed.remove("deliver")
        result.skipped.append("deliver")
    else:

        def do_deliver() -> DeliveryResult:
            delivered = handlers.deliver(settings, run_id, False)
            if not delivered.delivered and delivered.request_path is None:
                raise DeliveryError("delivery did not complete")
            return delivered

        result.delivery = stage("deliver", do_deliver)
        update_manifest(settings, run_id, {}, drop=("failure",))

    result.manifest = write_manifest(settings, run_id)
    log.write("run_finished", seconds=round(time.monotonic() - started, 1))
    return result
