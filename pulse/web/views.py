"""Read-only views of stored runs, shaped for the frontend.

Review keys, message IDs, and secrets never leave this module.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pulse.analysis.actions import pct
from pulse.analysis.quotes import describe_reviews, quote_candidates, theme_matcher
from pulse.analysis.topics import focus_topic
from pulse.compose.composer import (
    FAILURE_FILE,
    MAX_ATTEMPTS,
    NOTE_FILE,
    ComposeError,
    context_for,
    load_run,
    out_dir,
    week_label,
)
from pulse.compose.validate import validate
from pulse.config import OTHER_THEME, Settings, document_url, load_taxonomy
from pulse.models import PulseNote, Review, Theme
from pulse.process.language import MIN_WORDS
from pulse.process.pii import detect_pii, mask_pii
from pulse.render.renderer import render_markdown, subject
from pulse.retention import RETENTION_WEEKS
from pulse.run import Window, completed_run_id, local_date, week_start
from pulse.state import WORKFLOW, github_repo
from pulse.store.db import session
from pulse.store.delivery import DeliveryState, load_state
from pulse.store.reviews import load_reviews
from pulse.store.themes import load_assignments, load_themes, stored_window

SCHEDULE = "Monday 09:00 IST"
DOC_LABEL = "Groww Weekly Pulse — Running Log"
SOURCE_LABELS = {"play_store": "Play Store", "app_store": "App Store", "file_import": "Import"}
THEME_REVIEWS = 12
_HEADER_COUNT = re.compile(r"\bn=([\d,]+)")


class NotFound(LookupError):
    pass


@dataclass
class StoredRun:
    run_id: str
    window: Window
    state: DeliveryState
    manifest: dict[str, Any]
    themes: list[Theme]
    reviews: dict[str, Review]
    assignments: dict[str, str]
    confidence: dict[str, float]
    note: PulseNote | None
    failure: str | None

    @property
    def weeks(self) -> int:
        return max(1, round((self.window.end - self.window.start).days / 7))

    @property
    def total(self) -> int:
        if self.note:
            match = _HEADER_COUNT.search(self.note.period)
            if match:
                return int(match.group(1).replace(",", ""))
        counts = self.manifest.get("counts") or {}
        recorded = (counts.get("classified") or 0) + (counts.get("other") or 0)
        return recorded or len(self.assignments)

    def members(self, theme_id: str) -> list[tuple[Review, float]]:
        return [
            (self.reviews[key], self.confidence[key])
            for key, assigned in sorted(self.assignments.items())
            if assigned == theme_id
        ]


def _manifest(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _read_note(settings: Settings, run_id: str) -> PulseNote | None:
    path = out_dir(settings, run_id) / NOTE_FILE
    if not path.is_file():
        return None
    try:
        return PulseNote.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_failure(settings: Settings, run_id: str) -> str | None:
    path = out_dir(settings, run_id) / FAILURE_FILE
    if not path.is_file():
        return None
    lines = [ln[2:] for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
    return mask_pii(lines[-1]) if lines else "The last run failed."


def load_stored(settings: Settings, run_id: str) -> StoredRun:
    week_start(run_id)
    with session(settings.db_path) as conn:
        state = load_state(conn, run_id)
        span = stored_window(conn, run_id)
        if state is None or span is None:
            raise NotFound(f"No run found for {run_id}.")
        raw = conn.execute("SELECT manifest_json FROM runs WHERE run_id = ?", (run_id,))
        manifest = _manifest(raw.fetchone()[0])
        themes = [t for t in load_themes(conn, run_id) if t.theme_id != OTHER_THEME]
        assignments = load_assignments(conn, run_id)
        reviews = {r.review_key: r for r in load_reviews(conn, span.start, span.end)}
    kept = [a for a in assignments if a.review_key in reviews]
    return StoredRun(
        run_id,
        span,
        state,
        manifest,
        themes,
        {a.review_key: reviews[a.review_key] for a in kept},
        {a.review_key: a.theme_id for a in kept},
        {a.review_key: a.confidence for a in kept},
        _read_note(settings, run_id),
        _read_failure(settings, run_id),
    )


def doc_url(settings: Settings, state: DeliveryState | None = None) -> str | None:
    doc_id = (state.doc_id if state else None) or settings.pulse.delivery.doc_id
    return document_url(doc_id) if doc_id else None


def _step(done: str | None, step: str, pending: str | None) -> str:
    if done:
        return "done"
    if pending in (step, "agent"):
        return "unknown"
    return "pending"


def delivery_view(settings: Settings, run: StoredRun) -> dict[str, Any]:
    state = run.state
    return {
        "doc": _step(state.doc_id, "append_doc", state.pending_step),
        "email": _step(state.message_id, "send_email", state.pending_step),
        "pending_step": state.pending_step,
        "doc_url": doc_url(settings, state),
        "doc_label": DOC_LABEL,
        "recipient": settings.pulse.delivery.email_to,
        "subject": subject(run.run_id),
        "mode": settings.pulse.delivery.mode,
    }


def _status(run: StoredRun) -> str:
    return run.state.status or "running"


def _theme_view(theme: Theme) -> dict[str, Any]:
    return {
        "id": theme.theme_id,
        "label": theme.label,
        "description": theme.description,
        "rank": theme.rank,
        "reviews": theme.review_count,
        "share": pct(theme.volume_share),
        "avg_rating": round(theme.avg_rating, 1) if theme.avg_rating is not None else None,
        "negative": pct(theme.neg_share),
        "delta": round(theme.share_delta * 100, 1) if theme.share_delta is not None else None,
    }


def _summary(settings: Settings, run: StoredRun) -> dict[str, Any]:
    start = week_start(run.run_id)
    return {
        "run_id": run.run_id,
        "week_label": week_label(run.run_id),
        "week_start": start.isoformat(),
        "week_end": (start + timedelta(days=6)).isoformat(),
        "window_start": run.window.start.isoformat(),
        "window_end": run.window.end.isoformat(),
        "weeks": run.weeks,
        "status": _status(run),
        "reviews": run.total,
        "has_note": run.note is not None,
        "top_themes": [_theme_view(t) for t in run.themes[:3]],
        "delivery": delivery_view(settings, run),
    }


def current_run_id(settings: Settings) -> str:
    return completed_run_id(timezone=settings.pulse.window.timezone)


def _scheduler(settings: Settings) -> dict[str, Any] | None:
    if not (settings.root / WORKFLOW).is_file():
        return None
    repo = github_repo(settings.root)
    return {
        "name": "GitHub Actions",
        "url": f"https://github.com/{repo}/actions/workflows/{WORKFLOW.name}" if repo else None,
    }


def list_runs(settings: Settings) -> dict[str, Any]:
    with session(settings.db_path) as conn:
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT run_id FROM runs WHERE window_start IS NOT NULL ORDER BY run_id DESC"
            )
        ]
    return {
        "current": current_run_id(settings),
        "schedule": SCHEDULE,
        "scheduler": _scheduler(settings),
        "runs": [_summary(settings, load_stored(settings, rid)) for rid in ids],
    }


def _stats(run: StoredRun) -> dict[str, Any]:
    ratings = [r.rating for r in run.reviews.values() if r.rating is not None]
    return {
        "reviews": run.total,
        "avg_rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
        "weeks": run.weeks,
        "themes": len(run.themes),
        "negative": sum(r <= 2 for r in ratings),
        "neutral": sum(r == 3 for r in ratings),
        "positive": sum(r >= 4 for r in ratings),
    }


def _validation(settings: Settings, run: StoredRun) -> dict[str, Any] | None:
    if run.note is None:
        return None
    try:
        report = validate(run.note, context_for(settings, load_run(settings, run.run_id)))
    except ComposeError as exc:
        return {
            "passed": False,
            "word_count": None,
            "max_words": settings.pulse.note.max_words,
            "checks": [],
            "error": str(exc),
        }
    return {
        "passed": report.passed,
        "word_count": report.word_count,
        "max_words": report.max_words,
        "checks": [
            {"name": c.name, "passed": c.passed, "detail": mask_pii(c.detail)}
            for c in report.checks
        ],
        "error": None,
    }


def _note_view(note: PulseNote, run: StoredRun) -> dict[str, Any]:
    ids = {t.label: t.theme_id for t in run.themes}
    return {
        "week_label": note.week_label,
        "themes": [{**t.model_dump(), "id": ids.get(t.label)} for t in note.themes],
        "quotes": [q.model_dump(exclude={"review_key"}) for q in note.quotes],
        "actions": [{**a.model_dump(), "theme_id": ids.get(a.theme_label)} for a in note.actions],
        "markdown": render_markdown(note),
    }


def run_detail(settings: Settings, run_id: str) -> dict[str, Any]:
    run = load_stored(settings, run_id)
    return {
        **_summary(settings, run),
        "min_words": MIN_WORDS,
        "max_themes": settings.pulse.analysis.max_themes,
        "stats": _stats(run),
        "note": _note_view(run.note, run) if run.note else None,
        "validation": _validation(settings, run),
        "failure": run.failure,
    }


def _week_buckets(run: StoredRun) -> list[date]:
    """Mondays of the ISO weeks covered by the run, oldest first."""
    last = week_start(run.run_id)
    return [last - timedelta(weeks=i) for i in reversed(range(run.weeks))]


def _bucket_label(monday: date) -> str:
    return f"W{monday.isocalendar().week:02d}"


def _weekly_counts(run: StoredRun) -> dict[str, list[int]]:
    buckets = _week_buckets(run)
    index = {monday: i for i, monday in enumerate(buckets)}
    counts: dict[str, list[int]] = defaultdict(lambda: [0] * len(buckets))
    for key, theme_id in run.assignments.items():
        day = run.reviews[key].review_date
        slot = index.get(day - timedelta(days=day.weekday()))
        if slot is not None:
            counts[theme_id][slot] += 1
    return counts


_TERMS_CACHE: dict[int, list[str]] = {}


def _other_terms(run: StoredRun) -> list[str]:
    from types import SimpleNamespace

    from pulse.analysis.themes import distinctive_terms

    items = [
        SimpleNamespace(review=run.reviews[key], theme_id=theme_id)
        for key, theme_id in sorted(run.assignments.items())
    ]
    digest = hash(
        tuple(
            (i.review.review_key, i.review.text, i.review.rating, i.review.pii_flag, i.theme_id)
            for i in items
        )
    )
    if digest not in _TERMS_CACHE:
        if len(_TERMS_CACHE) > 32:
            _TERMS_CACHE.clear()
        terms = distinctive_terms(items, limit=6)  # type: ignore[arg-type]
        _TERMS_CACHE[digest] = [term for term, _ in terms]
    return _TERMS_CACHE[digest]


def themes_view(settings: Settings, run_id: str) -> dict[str, Any]:
    run = load_stored(settings, run_id)
    counts = run.manifest.get("counts") or {}
    other = counts.get("other")
    if other is None:
        other = sum(t == OTHER_THEME for t in run.assignments.values())
    in_pulse = {t.label for t in run.note.themes} if run.note else set()
    return {
        **_summary(settings, run),
        "themes": [{**_theme_view(t), "in_pulse": t.label in in_pulse} for t in run.themes],
        "other": other,
        "other_terms": _other_terms(run),
    }


def _safe(review: Review) -> bool:
    return not review.pii_flag and not detect_pii(review.text).pii_flag


def _review_view(review: Review, text: str | None = None) -> dict[str, Any]:
    return {
        "text": text or review.text,
        "source": SOURCE_LABELS.get(review.source, "Play Store"),
        "rating": review.rating,
        "date": review.review_date.isoformat(),
        "app_version": review.app_version,
    }


def theme_detail(settings: Settings, run_id: str, theme_id: str) -> dict[str, Any]:
    run = load_stored(settings, run_id)
    theme = next((t for t in run.themes if t.theme_id == theme_id), None)
    if theme is None:
        raise NotFound(f"No theme {theme_id!r} in {run_id}.")
    taxonomy = load_taxonomy(settings)
    members = describe_reviews(theme_id, run.members(theme_id), taxonomy)
    topic = focus_topic(theme_id, members)

    focus = None
    if run.note:
        focus = next((t.one_liner for t in run.note.themes if t.label == theme.label), None)
    if not focus and topic:
        focus = f"{topic.label} ({topic.mentions} complaints)"

    shown: list[dict[str, Any]] = []
    taken: set[str] = set()
    for quote in run.note.quotes if run.note else []:
        review = run.reviews.get(quote.review_key)
        if review and run.assignments.get(quote.review_key) == theme_id and _safe(review):
            shown.append(_review_view(review, quote.text))
            taken.add(review.review_key)

    candidates = quote_candidates(
        theme,
        [m for m in members if _safe(m.review)],
        run.window.end,
        "t",
        settings.pulse.analysis.recency_days,
        limit=THEME_REVIEWS,
        matcher=theme_matcher(taxonomy, theme_id),
        focus=topic,
    )
    for candidate in candidates:
        if candidate.review.review_key not in taken and len(shown) < THEME_REVIEWS:
            shown.append(_review_view(candidate.review))

    buckets = _week_buckets(run)
    volume = _weekly_counts(run)[theme_id]
    return {
        **_theme_view(theme),
        "focus": focus,
        "volume": [
            {"week": _bucket_label(b), "count": c} for b, c in zip(buckets, volume, strict=True)
        ],
        "samples": shown,
    }


def trends(settings: Settings, run_id: str) -> dict[str, Any]:
    run = load_stored(settings, run_id)
    buckets = _week_buckets(run)
    counts = _weekly_counts(run)
    totals = Counter[int]()
    for theme in run.themes:
        for i, n in enumerate(counts[theme.theme_id]):
            totals[i] += n
    return {
        "run_id": run_id,
        "start": buckets[0].isoformat(),
        "end": run.window.end.isoformat(),
        "weeks": [_bucket_label(b) for b in buckets],
        "series": [
            {
                "id": t.theme_id,
                "label": t.label,
                "shares": [
                    round(n / totals[i] * 100, 1) if totals[i] else 0.0
                    for i, n in enumerate(counts[t.theme_id])
                ],
            }
            for t in run.themes[:3]
        ],
    }


def pipeline_view(settings: Settings, run_id: str) -> dict[str, Any]:
    """Stage status for a run, including a week that has not been started."""
    from pulse.analysis.themes import run_window

    week_start(run_id)
    cfg = settings.pulse
    try:
        run: StoredRun | None = load_stored(settings, run_id)
    except NotFound:
        run = None

    if run is None:
        today = local_date(timezone=cfg.window.timezone)
        span = run_window(run_id, cfg.window.weeks, today)
        with session(settings.db_path) as conn:
            stored = load_reviews(conn, span.start, span.end)
        return {
            "run_id": run_id,
            "exists": False,
            "status": None,
            "failure": None,
            "stages": dict.fromkeys(("ingest", "analyze", "compose", "deliver"), "pending"),
            "ingest": {
                "stored": len(stored),
                "weeks": cfg.window.weeks,
                "duplicates": None,
                "pii_flagged": sum(r.pii_flag for r in stored),
                "source_status": None,
            },
            "analyze": {"taxonomy": None, "classified": None, "themes": None, "other": None},
            "compose": {
                "attempts": None,
                "max_attempts": MAX_ATTEMPTS,
                "tokens": None,
                "passed": None,
                "checks": None,
            },
            "delivery": None,
            "next_stage": "ingest",
        }

    manifest = run.manifest
    ingest = manifest.get("ingest") or {}
    counts = manifest.get("counts") or {}
    validation = _validation(settings, run)
    status = _status(run)

    analyzed = bool(run.themes)
    composed = status in ("validated", "delivered") and run.note is not None
    failed_stage = (manifest.get("failure") or {}).get("stage") if run.failure else None
    if failed_stage == "compose" and composed:
        failed_stage = None
    compose_failed = failed_stage in (None, "compose") and (
        status == "failed" or (run.failure is not None and not composed)
    )
    ingested = analyzed or bool(ingest)
    stages = {
        "ingest": "done" if ingested else "failed" if failed_stage == "ingest" else "pending",
        "analyze": "done" if analyzed else "failed" if failed_stage == "analyze" else "pending",
        "compose": "done" if composed else "failed" if compose_failed else "pending",
        "deliver": "done"
        if status == "delivered"
        else "failed"
        if run.state.pending_step or (failed_stage == "deliver" and composed)
        else "pending",
    }
    other = counts.get("other", sum(t == OTHER_THEME for t in run.assignments.values()))
    classified = counts.get("classified", len(run.assignments) - other)
    return {
        "run_id": run_id,
        "exists": True,
        "status": status,
        "failure": run.failure,
        "failure_stage": failed_stage or ("compose" if compose_failed else None),
        "stages": stages,
        "ingest": {
            "stored": run.total,
            "weeks": run.weeks,
            "duplicates": ingest.get("duplicates"),
            "pii_flagged": sum(r.pii_flag for r in run.reviews.values()),
            "source_status": ingest.get("status"),
        },
        "analyze": {
            "taxonomy": (manifest.get("analysis") or {}).get("taxonomy_version"),
            "classified": classified,
            "themes": len(run.themes),
            "other": other,
        },
        "compose": {
            "attempts": (manifest.get("validation") or {}).get("attempts"),
            "max_attempts": MAX_ATTEMPTS,
            "tokens": (manifest.get("llm") or {}).get("tokens"),
            "passed": sum(c["passed"] for c in validation["checks"]) if validation else None,
            "checks": len(validation["checks"]) if validation else None,
        },
        "delivery": delivery_view(settings, run),
        "next_stage": next((s for s, v in stages.items() if v != "done"), None),
    }


def settings_view(settings: Settings) -> dict[str, Any]:
    cfg = settings.pulse
    cols = cfg.ingest.file_import.columns
    return {
        "sources": list(cfg.app.sources),
        "min_words": MIN_WORDS,
        "weeks": cfg.window.weeks,
        "schedule": SCHEDULE,
        "scheduler": _scheduler(settings),
        "recipient": cfg.delivery.email_to,
        "doc_url": doc_url(settings),
        "doc_label": DOC_LABEL,
        "mode": cfg.delivery.mode,
        "retention_weeks": RETENTION_WEEKS,
        "import_columns": [cols.text, cols.rating, cols.date],
    }
