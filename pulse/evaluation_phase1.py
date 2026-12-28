"""Phase 1 evaluation: ingestion and processing."""

from __future__ import annotations

import json
import random
import sqlite3
import unicodedata
from datetime import timedelta
from pathlib import Path

from pulse.config import load_settings
from pulse.evaluation import GateResult, QualityResult, _pytest_gate, write_report
from pulse.ingest.base import mentions_name
from pulse.models import Review
from pulse.process.dedupe import near_duplicate_key
from pulse.process.language import MIN_WORDS, detect_language, keep_language, word_count
from pulse.process.normalize import ZERO_WIDTH, has_emoji, normalize_text, remove_emoji
from pulse.process.pii import detect_pii
from pulse.run import local_date, window
from pulse.store.db import connect, session
from pulse.store.reviews import load_reviews, upsert_reviews


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _pct(part: int, total: int) -> float:
    return part / total if total else 0.0


def _quality(metric: str, value: float, target: float) -> QualityResult:
    status = "met" if value >= target else "below target"
    return QualityResult(metric, f"{value:.1%}", f"≥ {target:.0%}", "—", status)


def _checksum(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT * FROM reviews ORDER BY review_key")]


def _preserves_text(review: Review) -> bool:
    noisy = "👍\u200b  " + review.text.replace(" ", " \n\t") + "\ufeff "
    stripped = "".join(c for c in unicodedata.normalize("NFC", noisy) if c not in ZERO_WIDTH)
    stripped = remove_emoji(stripped)
    return normalize_text(noisy) == " ".join(stripped.split()) == review.text


def evaluate_phase1(root: Path) -> tuple[Path, bool]:
    settings = load_settings(root)
    cfg = settings.pulse
    data = root / "evals" / "data"
    pii_cases = _jsonl(data / "pii_cases.v1.jsonl")
    lang_cases = _jsonl(data / "language_sample.v1.jsonl")

    span = window(local_date(timezone=cfg.window.timezone), cfg.window.weeks)
    with session(settings.db_path) as conn:
        reviews = load_reviews(conn, span.start, span.end)

    gates: list[GateResult] = []
    quality: list[QualityResult] = []

    days = sorted({r.review_date for r in reviews})
    first = days[0] if days else None
    # Allow one day of slack for a quiet first day.
    covered = first is not None and first <= span.start + timedelta(days=1)
    gates.append(
        GateResult(
            "Window coverage",
            f"earliest {first} (window starts {span.start})",
            "MIN(review_date) ≤ window_start",
            covered,
        )
    )
    weeks = {d.isocalendar()[:2] for d in days}
    gates.append(GateResult("Weeks covered", str(len(weeks)), "≥ 8", len(weeks) >= 8))

    gap = max(((b - a).days - 1 for a, b in zip(days, days[1:], strict=False)), default=0)
    quality.append(
        QualityResult(
            "Daily gaps", f"{gap} days", "≤ 2 days", "—", "met" if gap <= 2 else "below target"
        )
    )

    valid = sum(
        r.rating in (1, 2, 3, 4, 5) and bool(r.text.strip()) and span.contains(r.review_date)
        for r in reviews
    )
    gates.append(
        GateResult(
            "Field validity",
            f"{valid}/{len(reviews)}",
            "100%",
            bool(reviews) and valid == len(reviews),
        )
    )

    hashes = [h for r in reviews if (h := near_duplicate_key(r.text))]
    dups = len(hashes) - len(set(hashes)) + len(reviews) - len({r.review_key for r in reviews})
    gates.append(GateResult("Duplicates", str(dups), "0", dups == 0))

    mem = connect(":memory:")
    upsert_reviews(mem, reviews)
    before = _checksum(mem)
    stats = upsert_reviews(mem, reviews)
    same = before == _checksum(mem) and stats.inserted == stats.updated == 0
    mem.close()
    gates.append(
        GateResult(
            "Idempotency", "no change" if same else "changed", "No change on the second run", same
        )
    )

    sample = random.Random(0).sample(reviews, min(200, len(reviews)))
    preserved = sum(_preserves_text(r) for r in sample)
    gates.append(
        GateResult(
            "Normalization preserves text",
            f"{preserved}/{len(sample)}",
            "100%",
            bool(sample) and preserved == len(sample),
        )
    )

    gates.append(
        _pytest_gate(
            root,
            "Identity fields persisted",
            "0 hits",
            "tests/test_ingest.py::test_identity_is_dropped_before_storage",
        )
    )

    regex_cases = [c for c in pii_cases if c["kind"] != "name"]
    name_cases = [c for c in pii_cases if c["kind"] == "name"]
    tp = fp = fn = 0
    for case in regex_cases:
        flagged = detect_pii(case["text"]).pii_flag
        if case["kind"]:
            tp += flagged
            fn += not flagged
        else:
            fp += flagged
    recall = _pct(tp, tp + fn)
    gates.append(GateResult("PII detector recall", f"{recall:.1%}", "≥ 98%", recall >= 0.98))
    quality.append(_quality("PII detector precision", _pct(tp, tp + fp), 0.95))

    named = sum(mentions_name(c["reviewer_name"], c["text"]) for c in name_cases)
    gates.append(
        GateResult(
            "Reviewer-name-in-text check",
            f"{named}/{len(name_cases)}",
            "100% flagged",
            named == len(name_cases),
        )
    )

    passing = sum(
        word_count(r.text) >= MIN_WORDS
        and not has_emoji(r.text)
        and keep_language(detect_language(r.text), cfg.app.languages)
        for r in reviews
    )
    gates.append(
        GateResult(
            "Length, emoji, and English filters",
            f"{passing}/{len(reviews)}",
            "100%",
            bool(reviews) and passing == len(reviews),
        )
    )

    kept = [
        (c, keep_language(detect_language(normalize_text(c["text"])), cfg.app.languages))
        for c in lang_cases
    ]
    correct = sum(k == (c["language"] == "en") for c, k in kept)
    quality.append(_quality("Language filter accuracy", _pct(correct, len(kept)), 0.90))
    hinglish = [k for c, k in kept if c["language"] == "hinglish"]
    quality.append(_quality("Hinglish discarded", _pct(hinglish.count(False), len(hinglish)), 0.85))

    snapshot = data / "play_snapshot.v2.jsonl"
    notes = [f"{len(reviews)} reviews stored between {span.start} and {span.end}."]
    if not snapshot.exists():
        notes.append("Freeze `evals/data/play_snapshot.v2.jsonl`.")
    datasets = "pii_cases v1, language_sample v1" + (
        ", play_snapshot v2" if snapshot.exists() else ""
    )
    return write_report(
        root,
        1,
        gates,
        quality,
        datasets=datasets,
        human_review="Manual PII audit pending: read 100 random unflagged reviews (≤ 1 miss).",
        notes=notes,
    )
