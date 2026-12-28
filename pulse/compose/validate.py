"""Guardrail checks that every pulse note must pass."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pulse.analysis.actions import pct
from pulse.analysis.quotes import excerpt_body
from pulse.models import PulseNote, Review, Theme
from pulse.process.pii import detect_pii
from pulse.render.renderer import count_words, render_all

_PERCENT = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*(?:%|per\s?cent\b|pct\b)")
_COUNT = re.compile(r"(?i)\b(\d[\d,]*)\s+(?:reviews?|users?|complaints?|customers?|investors?)\b")
_HEADER_COUNT = re.compile(r"\bn=([\d,]+)")

CHECKS = (
    "counts",
    "word_count",
    "verbatim_quotes",
    "no_pii",
    "action_themes",
    "theme_count",
    "numbers",
)


@dataclass
class ValidationContext:
    run_id: str
    themes: Sequence[Theme]  # every theme kept for the run, in rank order
    reviews: Mapping[str, Review]
    assignments: Mapping[str, str]  # review_key -> theme_id
    max_words: int = 250
    max_themes: int = 7

    @property
    def top(self) -> list[Theme]:
        return sorted(self.themes, key=lambda t: t.rank or 0)[:3]


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str
    quotes: list[int] = field(default_factory=list)  # indexes of offending quotes


@dataclass
class ValidationReport:
    checks: list[CheckResult]
    word_count: int
    max_words: int

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]

    def failed(self, name: str) -> CheckResult | None:
        return next((c for c in self.failures if c.name == name), None)

    def feedback(self) -> str:
        lines = []
        for check in self.failures:
            if check.name == "word_count":
                over = self.word_count - self.max_words
                lines.append(f"- The note is too long: shorten by {over} words.")
            elif check.name == "numbers":
                lines.append(f"- Unsupported figure ({check.detail}). Remove all figures.")
            elif check.name == "no_pii":
                lines.append("- Remove any personal data, contact details, or links.")
            elif check.name == "action_themes":
                lines.append(f"- {check.detail}. Use only the listed top theme IDs.")
            elif check.name == "counts":
                lines.append(f"- {check.detail}. Return exactly three of each.")
            else:
                lines.append(f"- {check.detail}")
        return "\n".join(lines)


def _result(name: str, problems: list[str], ok: str, quotes: list[int] | None = None):
    if problems:
        return CheckResult(name, False, "; ".join(problems), quotes or [])
    return CheckResult(name, True, ok)


def _counts(note: PulseNote) -> CheckResult:
    problems = [
        f"{len(items)} {name} (expected 3)"
        for name, items in (
            ("themes", note.themes),
            ("quotes", note.quotes),
            ("actions", note.actions),
        )
        if len(items) != 3
    ]
    return _result("counts", problems, "3 themes, 3 quotes, 3 actions")


def _verbatim(note: PulseNote, ctx: ValidationContext) -> CheckResult:
    problems, bad = [], []
    top = ctx.top
    for i, quote in enumerate(note.quotes):
        review = ctx.reviews.get(quote.review_key)
        body = excerpt_body(quote.text)
        if review is None:
            problem = "source review not found"
        elif not body.strip() or (body not in review.text and quote.text not in review.text):
            problem = "is not an exact substring of its review"
        elif i >= len(top) or ctx.assignments.get(quote.review_key) != top[i].theme_id:
            problem = "does not come from the theme it illustrates"
        else:
            continue
        problems.append(f"quote {i + 1} {problem}")
        bad.append(i)
    return _result("verbatim_quotes", problems, "all quotes verbatim", bad)


def _doc_text(doc: str) -> str:
    payload = json.loads(doc)
    parts = [payload["title"]]
    for block in payload["blocks"]:
        for key in ("text", "attribution"):
            if key in block:
                parts.append(block[key])
        for item in block.get("items", []):
            parts.append(item["bold"] + item["text"])
    return "\n".join(parts)


def _pii(note: PulseNote, ctx: ValidationContext, outputs: Mapping[str, str]) -> CheckResult:
    problems, bad = [], []
    for i, quote in enumerate(note.quotes):
        review = ctx.reviews.get(quote.review_key)
        flagged = review is not None and (review.pii_flag or detect_pii(review.text).pii_flag)
        if flagged or detect_pii(quote.text).pii_flag:
            problems.append(f"quote {i + 1} contains PII")
            bad.append(i)
    for name, text in outputs.items():
        kinds = sorted({s.kind for s in detect_pii(text).spans})
        if kinds:
            problems.append(f"{name} contains {', '.join(kinds)}")
    return _result("no_pii", problems, "no PII in note, email, or doc", bad)


def _actions(note: PulseNote, ctx: ValidationContext) -> CheckResult:
    labels = {t.label for t in ctx.top}
    problems = [
        f"action {i + 1} references {a.theme_label!r}, which is not a top-3 theme"
        for i, a in enumerate(note.actions)
        if a.theme_label not in labels
    ]
    return _result("action_themes", problems, "every action maps to a top-3 theme")


def _theme_count(ctx: ValidationContext) -> CheckResult:
    n = len(ctx.themes)
    limit = min(ctx.max_themes, 7)
    problems = [f"run has {n} themes (limit {limit})"] if n > limit else []
    return _result("theme_count", problems, f"{n} themes in run")


def _numbers(note: PulseNote, ctx: ValidationContext) -> CheckResult:
    top = ctx.top
    by_label = {t.label: t for t in top}
    problems: list[str] = []
    total = len(ctx.assignments)

    header = _HEADER_COUNT.search(note.period)
    if header is None or int(header.group(1).replace(",", "")) != total:
        problems.append(f"header count does not match {total:,} reviews")
    if _PERCENT.search(note.period) or _PERCENT.search(note.week_label):
        problems.append("unexpected percentage in header")

    def scan(where: str, text: str, theme: Theme | None) -> None:
        allowed = {pct(theme.volume_share), pct(theme.neg_share)} if theme else set()
        for m in _PERCENT.finditer(text):
            if float(m.group(1)) not in allowed:
                problems.append(f"{where} says {m.group(0)}")
        counts = {total} | ({theme.review_count} if theme else set())
        for m in _COUNT.finditer(text):
            if int(m.group(1).replace(",", "")) not in counts:
                problems.append(f"{where} says {m.group(0)}")

    for i, line in enumerate(note.themes):
        theme = top[i] if i < len(top) else None
        if theme is None or line.label != theme.label:
            problems.append(f"theme {i + 1} is not the ranked theme {theme.label if theme else ''}")
            continue
        expected = pct(theme.volume_share)
        if line.share_pct != expected:
            problems.append(f"theme {i + 1} shows {line.share_pct}% but is {expected}%")
        scan(f"theme {i + 1}", line.one_liner, theme)
    for i, action in enumerate(note.actions):
        scan(f"action {i + 1}", f"{action.title} {action.detail}", by_label.get(action.theme_label))
    # Figures inside verbatim quotes are the reviewer's own words and are not checked.
    return _result("numbers", problems, "all figures match computed stats")


def validate(note: PulseNote, ctx: ValidationContext) -> ValidationReport:
    rendered = render_all(note, ctx.run_id)
    words = count_words(rendered.markdown)
    length = CheckResult(
        "word_count", words <= ctx.max_words, f"{words} words (limit {ctx.max_words})"
    )
    outputs = {
        "note": rendered.markdown,
        "email": rendered.email,
        "doc": _doc_text(rendered.doc),
    }
    checks = [
        _counts(note),
        length,
        _verbatim(note, ctx),
        _pii(note, ctx, outputs),
        _actions(note, ctx),
        _theme_count(ctx),
        _numbers(note, ctx),
    ]
    return ValidationReport(checks, words, ctx.max_words)
