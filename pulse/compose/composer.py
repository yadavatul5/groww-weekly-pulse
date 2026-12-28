"""Assemble, validate, and save the weekly pulse note."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from pulse.analysis.actions import (
    ActionIdea,
    ThemeSummary,
    generate_actions,
    pct,
    quote_texts,
    summarize_themes,
)
from pulse.analysis.quotes import (
    QuoteError,
    QuoteSelection,
    ThemedReview,
    describe_reviews,
    excerpt_body,
    select_quotes,
    shorten_quote,
    word_count,
)
from pulse.compose.validate import ValidationContext, ValidationReport, validate
from pulse.config import OTHER_THEME, Settings, load_taxonomy
from pulse.llm.client import LLMClient, LLMError
from pulse.models import Action, PulseNote, Quote, Review, Theme, ThemeLine
from pulse.process.pii import mask_pii
from pulse.prompts import PROMPT_VERSIONS, render_prompt
from pulse.render.renderer import count_words, render_all, render_markdown
from pulse.run import Window, week_start
from pulse.store.db import session
from pulse.store.reviews import load_reviews
from pulse.store.themes import load_assignments, load_themes, stored_window

MAX_ATTEMPTS = 3
NOTE_FILE = "note.json"
FAILURE_FILE = "failure.md"
OUTPUT_FILES = ("pulse.md", "email.txt", "doc.json", NOTE_FILE)


class ComposeError(RuntimeError):
    pass


class Prose(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme_id: str
    one_liner: str
    detail: str


class ComposeProse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    themes: list[Prose]


@dataclass
class RunData:
    run_id: str
    window: Window
    themes: list[Theme]
    reviews: dict[str, Review]
    assignments: dict[str, str]
    confidence: dict[str, float]

    @property
    def top(self) -> list[Theme]:
        return self.themes[:3]


@dataclass
class ComposeResult:
    note: PulseNote
    report: ValidationReport
    attempts: int
    tokens: int
    directory: Path


def out_dir(settings: Settings, run_id: str) -> Path:
    return settings.root / "out" / run_id


def load_run(settings: Settings, run_id: str) -> RunData:
    with session(settings.db_path) as conn:
        span = stored_window(conn, run_id)
        themes = [t for t in load_themes(conn, run_id) if t.theme_id != OTHER_THEME]
        assignments = load_assignments(conn, run_id)
        if span is None or not themes:
            raise ComposeError(f"no analysis for {run_id}; run `pulse analyze --run {run_id}`")
        reviews = {r.review_key: r for r in load_reviews(conn, span.start, span.end)}
    kept = [a for a in assignments if a.review_key in reviews]
    if len(kept) != len(assignments):
        raise ComposeError(f"reviews for {run_id} changed; run `pulse analyze --run {run_id}`")
    if len(themes) < 3:
        raise ComposeError(f"{run_id} has only {len(themes)} themes; 3 are needed")
    return RunData(
        run_id,
        span,
        themes,
        reviews,
        {a.review_key: a.theme_id for a in kept},
        {a.review_key: a.confidence for a in kept},
    )


def context_for(settings: Settings, data: RunData) -> ValidationContext:
    return ValidationContext(
        data.run_id,
        data.themes,
        data.reviews,
        data.assignments,
        settings.pulse.note.max_words,
        settings.pulse.analysis.max_themes,
    )


def _day(d: date) -> str:
    return f"{d.day} {d:%b}"


def week_label(run_id: str) -> str:
    start = week_start(run_id)
    end = start + timedelta(days=6)
    if start.year != end.year:
        return f"Week of {_day(start)} {start.year}–{_day(end)} {end.year}"
    if start.month != end.month:
        return f"Week of {_day(start)}–{_day(end)} {end.year}"
    return f"Week of {start.day}–{_day(end)} {end.year}"


def period_label(span: Window, total: int) -> str:
    start = _day(span.start)
    if span.start.year != span.end.year:
        start += f" {span.start.year}"
    return (
        f"Reviews analysed: {start} – {_day(span.end)} {span.end.year} · n={total:,} · "
        "English Play Store reviews, 8+ words"
    )


def trend(delta: float | None) -> str | None:
    if delta is None:
        return None
    if delta >= 0.005:
        return "up"
    if delta <= -0.005:
        return "down"
    return "flat"


def clean_prose(text: str) -> str:
    text = re.sub(r"[*_`#]+", "", text)
    text = " ".join(text.split()).strip(" -—–:")
    return text


def build_note(
    data: RunData,
    quotes: Sequence[Quote],
    actions: Sequence[ActionIdea],
    prose: dict[str, Prose],
) -> PulseNote:
    labels = {t.theme_id: t.label for t in data.themes}
    lines = [
        ThemeLine(
            label=t.label,
            share_pct=pct(t.volume_share),
            trend=trend(t.share_delta),
            one_liner=clean_prose(prose[t.theme_id].one_liner) if t.theme_id in prose else "",
        )
        for t in data.top
    ]
    order = {t.theme_id: i for i, t in enumerate(data.top)}
    items = []
    for idea in sorted(actions, key=lambda a: order.get(a.theme_id, 99)):
        written = prose.get(idea.theme_id)
        detail = clean_prose(written.detail) if written else clean_prose(idea.detail)
        items.append(
            Action(
                title=clean_prose(idea.title).rstrip("."),
                detail=detail,
                theme_label=labels.get(idea.theme_id, idea.theme_id),
            )
        )
    # Unchecked construction lets the validator report wrong counts.
    return PulseNote.model_construct(
        week_label=week_label(data.run_id),
        period=period_label(data.window, len(data.assignments)),
        themes=lines,
        quotes=list(quotes),
        actions=items,
    )


def prose_budget(skeleton: PulseNote, max_words: int) -> tuple[int, int]:
    """Words available for each one-liner and each action detail."""
    free = max(0, max_words - count_words(render_markdown(skeleton)) - 6)
    per_theme = free // 3
    one_liner = max(4, min(14, per_theme * 2 // 5))
    detail = max(5, min(20, per_theme - one_liner))
    return one_liner, detail


def _action_problem(actions: Sequence[ActionIdea], top: Sequence[Theme]) -> str | None:
    ids = [a.theme_id for a in actions]
    expected = [t.theme_id for t in top]
    if len(ids) != 3:
        return f"Return exactly 3 actions (got {len(ids)})."
    if sorted(ids) != sorted(expected):
        return f"Return one action for each of these theme IDs: {', '.join(expected)}."
    if any(not clean_prose(a.title) for a in actions):
        return "Every action needs a title."
    return None


def _write_prose(
    llm: LLMClient,
    summaries: Sequence[ThemeSummary],
    actions: Sequence[ActionIdea],
    budget: tuple[int, int],
    feedback: str,
    quotes: Mapping[str, Quote] | None = None,
) -> dict[str, Prose]:
    by_theme = {
        a.theme_id: a.model_copy(update={"title": mask_pii(a.title), "detail": mask_pii(a.detail)})
        for a in actions
    }
    prompt = render_prompt(
        "compose",
        themes=summaries,
        actions=by_theme,
        quotes=quote_texts(quotes),
        one_liner_words=budget[0],
        detail_words=budget[1],
        feedback=mask_pii(feedback),
    )
    result = llm.complete_json(prompt, ComposeProse)
    return {p.theme_id.strip(): p for p in result.themes}


def _members(settings: Settings, data: RunData) -> dict[str, list[ThemedReview]]:
    taxonomy = load_taxonomy(settings)
    groups: dict[str, list[tuple[Review, float]]] = defaultdict(list)
    for key, theme_id in sorted(data.assignments.items()):
        groups[theme_id].append((data.reviews[key], data.confidence[key]))
    return {
        t.theme_id: describe_reviews(t.theme_id, groups[t.theme_id], taxonomy) for t in data.top
    }


def _set_status(settings: Settings, run_id: str, status: str, manifest: dict) -> None:
    with session(settings.db_path) as conn:
        row = conn.execute("SELECT manifest_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        merged = json.loads(row[0]) if row and row[0] else {}
        merged.update(manifest)
        conn.execute(
            "UPDATE runs SET status = ?, manifest_json = ?, updated_at = ? WHERE run_id = ?",
            (status, json.dumps(merged), datetime.now(UTC).isoformat(timespec="seconds"), run_id),
        )


def _llm_manifest(llm: LLMClient) -> dict:
    return {
        "provider": llm.provider,
        "model": llm.model,
        "prompt_versions": dict(PROMPT_VERSIONS),
        "tokens": llm.tokens_used,
    }


def _fail(
    settings: Settings,
    run_id: str,
    llm: LLMClient,
    reasons: list[str],
    attempts: int,
    report: ValidationReport | None = None,
) -> ComposeError:
    directory = out_dir(settings, run_id)
    directory.mkdir(parents=True, exist_ok=True)
    for name in OUTPUT_FILES:
        (directory / name).unlink(missing_ok=True)
    body = "\n".join(f"- {mask_pii(r)}" for r in reasons)
    path = directory / FAILURE_FILE
    path.write_text(
        f"# Compose failed — {run_id}\n\nAttempts: {attempts}\n\n{body}\n", encoding="utf-8"
    )
    _set_status(
        settings,
        run_id,
        "failed",
        {
            "llm": _llm_manifest(llm),
            "validation": {
                "attempts": attempts,
                "word_count": report.word_count if report else None,
                "passed": False,
            },
        },
    )
    return ComposeError(f"compose failed for {run_id}: {mask_pii(reasons[0])} (see {path})")


def _trim_quotes(selection: QuoteSelection, data: RunData, over: int) -> None:
    cut = max(2, over // 3 + 1)
    for theme_id, quote in selection.quotes.items():
        words = word_count(excerpt_body(quote.text))
        target = max(10, words - cut)
        if target < words:
            selection.quotes[theme_id] = shorten_quote(
                quote, data.reviews[quote.review_key].text, target
            )


def compose(settings: Settings, run_id: str, llm: LLMClient) -> ComposeResult:
    data = load_run(settings, run_id)
    ctx = context_for(settings, data)
    if len(data.themes) > min(ctx.max_themes, 7):
        raise _fail(settings, run_id, llm, [f"run has {len(data.themes)} themes"], 0)

    taxonomy = load_taxonomy(settings)
    members = _members(settings, data)
    summaries = summarize_themes(data.top, members, taxonomy, data.window.end)
    history: list[str] = []
    report: ValidationReport | None = None
    attempt = 0
    try:
        selection = select_quotes(
            llm,
            data.top,
            members,
            taxonomy,
            data.window.end,
            settings.pulse.analysis.recency_days,
        )
        actions = generate_actions(llm, summaries, quotes=selection.quotes)
        feedback = ""
        shrink = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            quotes = [selection.quotes[t.theme_id] for t in data.top]
            skeleton = build_note(
                data, quotes, [a.model_copy(update={"detail": ""}) for a in actions], {}
            )
            budget = prose_budget(skeleton, ctx.max_words - shrink)
            prose = _write_prose(llm, summaries, actions, budget, feedback, selection.quotes)
            note = build_note(data, quotes, actions, prose)
            report = validate(note, ctx)

            extra = []
            problem = _action_problem(actions, data.top)
            if problem:
                extra.append(problem)
            if any(not t.one_liner for t in note.themes) or any(not a.detail for a in note.actions):
                extra.append("Every theme needs a one_liner and every action a detail.")
            if report.passed and not extra:
                return _save(settings, run_id, llm, note, report, attempt)

            reasons = [c.detail for c in report.failures] + extra
            history.append(f"Attempt {attempt}: " + "; ".join(reasons))
            if report.failed("theme_count") or attempt == MAX_ATTEMPTS:
                break

            feedback = "\n".join([report.feedback(), *(f"- {e}" for e in extra)]).strip()
            for name in ("verbatim_quotes", "no_pii"):
                failed = report.failed(name)
                for index in failed.quotes if failed else []:
                    if index < len(data.top):
                        theme_id = data.top[index].theme_id
                        if selection.quotes[theme_id].review_key == quotes[index].review_key:
                            selection.replace(theme_id)
            if report.failed("word_count"):
                over = report.word_count - ctx.max_words
                shrink += over
                _trim_quotes(selection, data, over // 2)
            if problem or report.failed("action_themes"):
                actions = generate_actions(llm, summaries, feedback, selection.quotes)
    except (LLMError, QuoteError) as exc:
        raise _fail(settings, run_id, llm, [str(exc), *history], attempt, report) from exc
    raise _fail(settings, run_id, llm, history, attempt, report)


def _save(
    settings: Settings,
    run_id: str,
    llm: LLMClient,
    note: PulseNote,
    report: ValidationReport,
    attempts: int,
) -> ComposeResult:
    note = PulseNote.model_validate(note.model_dump())
    directory = out_dir(settings, run_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / FAILURE_FILE).unlink(missing_ok=True)
    for name, content in render_all(note, run_id).files.items():
        (directory / name).write_text(content, encoding="utf-8")
    (directory / NOTE_FILE).write_text(note.model_dump_json(indent=2) + "\n", encoding="utf-8")
    _set_status(
        settings,
        run_id,
        "validated",
        {
            "llm": _llm_manifest(llm),
            "validation": {"attempts": attempts, "word_count": report.word_count, "passed": True},
        },
    )
    return ComposeResult(note, report, attempts, llm.tokens_used, directory)


def preview(settings: Settings, run_id: str) -> tuple[str, ValidationReport]:
    path = out_dir(settings, run_id) / NOTE_FILE
    if not path.is_file():
        failure = out_dir(settings, run_id) / FAILURE_FILE
        if failure.is_file():
            raise ComposeError(f"the last compose for {run_id} failed; see {failure}")
        raise ComposeError(f"no note for {run_id}; run `pulse compose --run {run_id}`")
    note = PulseNote.model_validate_json(path.read_text(encoding="utf-8"))
    data = load_run(settings, run_id)
    return render_markdown(note), validate(note, context_for(settings, data))
