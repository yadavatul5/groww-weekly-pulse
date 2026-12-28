"""Phase 2 evaluation: theme analysis."""

from __future__ import annotations

import os
import shutil
import socket
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import numpy as np
from sklearn.metrics import adjusted_rand_score, cohen_kappa_score, confusion_matrix, f1_score

from pulse.analysis.embed import Embedder, SentenceTransformerEmbedder, normalize_rows
from pulse.analysis.themes import AnalysisResult, ThemeClassifier, analyze, analyze_reviews
from pulse.config import OTHER_THEME, Settings, load_settings, load_taxonomy
from pulse.evaluation import GateResult, QualityResult, _pytest_gate, write_report
from pulse.evaluation_phase1 import _jsonl
from pulse.models import Review
from pulse.run import previous_run_id, run_id, week_start, window
from pulse.store.db import session
from pulse.store.reviews import upsert_reviews
from pulse.store.themes import load_assignments, load_themes, save_analysis


@contextmanager
def _network_blocked() -> Iterator[list[str]]:
    attempts: list[str] = []
    original = socket.socket.connect
    original_ex = socket.socket.connect_ex
    original_dns = socket.getaddrinfo

    def deny(*args, **kwargs):
        attempts.append(repr(args[1:] or args))
        raise OSError("network access is blocked during evaluation")

    socket.socket.connect = deny
    socket.socket.connect_ex = deny
    socket.getaddrinfo = deny
    try:
        yield attempts
    finally:
        socket.socket.connect = original
        socket.socket.connect_ex = original_ex
        socket.getaddrinfo = original_dns


def _quality(
    metric: str,
    value: float,
    target: float,
    minimum: float | None = None,
    lower_is_better: bool = False,
    pct: bool = False,
) -> QualityResult:
    fmt = (lambda v: f"{v:.1%}") if pct else (lambda v: f"{v:.2f}")
    sign = "≤" if lower_is_better else "≥"
    ok = (lambda v, t: v <= t) if lower_is_better else (lambda v, t: v >= t)
    if ok(value, target):
        status = "met"
    elif minimum is not None and not ok(value, minimum):
        status = "below minimum"
    else:
        status = "below target"
    floor = "—" if minimum is None else f"{sign} {fmt(minimum)}"
    return QualityResult(metric, fmt(value), f"{sign} {fmt(target)}", floor, status)


def _max_centroid_similarity(result: AnalysisResult) -> float:
    centroids = []
    for theme in result.themes:
        rows = [
            c.vectors.mean(axis=0)
            for c in result.classifications
            if c.theme_id == theme.theme_id and c.vectors.shape[0]
        ]
        centroids.append(np.mean(rows, axis=0))
    if len(centroids) < 2:
        return 0.0
    matrix = normalize_rows(np.stack(centroids))
    sims = matrix @ matrix.T
    np.fill_diagonal(sims, -1.0)
    return float(sims.max())


def _confusion_md(labels: list[str], gold: list[str], pred: list[str]) -> str:
    matrix = confusion_matrix(gold, pred, labels=labels)
    header = "| Gold \\ Predicted | " + " | ".join(labels) + " |"
    lines = [header, "|---" * (len(labels) + 1) + "|"]
    for label, row in zip(labels, matrix, strict=True):
        lines.append(f"| {label} | " + " | ".join(str(int(v)) for v in row) + " |")
    return "\n## Confusion matrix (held-out split)\n" + "\n".join(lines) + "\n"


def _offline_cli(root: Path, rid: str) -> tuple[bool, str]:
    from typer.testing import CliRunner

    from pulse.cli import app

    previous = os.environ.get("PULSE_ROOT")
    os.environ["PULSE_ROOT"] = str(root)
    try:
        with _network_blocked() as attempts:
            outcome = CliRunner().invoke(app, ["analyze", "--run", rid])
    finally:
        if previous is None:
            os.environ.pop("PULSE_ROOT", None)
        else:
            os.environ["PULSE_ROOT"] = previous
    if outcome.exit_code != 0:
        return False, f"failed: {outcome.output.strip()[-120:]}"
    if attempts:
        return False, f"{len(attempts)} network attempts"
    return True, "completed offline"


def evaluate_phase2(root: Path, embedder: Embedder | None = None) -> tuple[Path, bool]:
    settings = load_settings(root)
    config = settings.pulse.analysis
    taxonomy = load_taxonomy(settings)
    data = root / "evals" / "data"
    snapshot = [Review(**r) for r in _jsonl(data / "play_snapshot.v2.jsonl")]
    golden = _jsonl(data / "golden_themes.v1.jsonl")
    by_key = {r.review_key: r for r in snapshot}

    rid = run_id(max(r.review_date for r in snapshot))
    end = week_start(rid) + timedelta(days=6)
    span = window(end, settings.pulse.window.weeks)
    reviews = [r for r in snapshot if span.contains(r.review_date)]
    offline_embedder = embedder or SentenceTransformerEmbedder(config.embedding_model)

    gates: list[GateResult] = []
    quality: list[QualityResult] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        shutil.copytree(root / "config", tmp_root / "config")
        temp: Settings = load_settings(tmp_root)
        with session(temp.db_path) as conn:
            upsert_reviews(conn, snapshot)
            save_analysis(conn, rid, span, [], [], {})

        started = time.perf_counter()
        if embedder is None:
            offline_ok, offline_detail = _offline_cli(tmp_root, rid)
        else:
            analyze(temp, rid, embedder)
            offline_ok, offline_detail = True, "skipped (injected embedder)"
        elapsed = time.perf_counter() - started

        with session(temp.db_path) as conn:
            themes = load_themes(conn, rid)
            assignments = load_assignments(conn, rid)
            classifier = ThemeClassifier(taxonomy, config, offline_embedder, conn)
            runs = [analyze_reviews(rid, span, reviews, classifier) for _ in range(3)]
            prev_span = window(end - timedelta(weeks=1), settings.pulse.window.weeks)
            prev_reviews = [r for r in snapshot if prev_span.contains(r.review_date)]
            previous = analyze_reviews(previous_run_id(rid), prev_span, prev_reviews, classifier)

    result = runs[0]
    gates.append(
        GateResult(
            "Theme count",
            str(len(themes)),
            f"≤ {config.max_themes}",
            0 < len(themes) <= config.max_themes,
        )
    )
    ranked_ids = {t.theme_id for t in themes}
    gates.append(
        GateResult(
            '"Other" not ranked',
            "absent" if OTHER_THEME not in ranked_ids else "present",
            "Always",
            OTHER_THEME not in ranked_ids,
        )
    )
    keys = [a.review_key for a in assignments]
    full = len(keys) == len(reviews) and set(keys) == {r.review_key for r in reviews}
    gates.append(GateResult("Full assignment", f"{len(keys)}/{len(reviews)}", "100%", full))

    quality.append(
        _quality("Negative other share", result.negative_other_share, 0.20, 0.30, True, True)
    )
    overall = result.other_count / len(reviews)
    quality.append(QualityResult("Overall other share", f"{overall:.1%}", "—", "—", "reported"))
    smallest = min((t.volume_share or 0.0 for t in themes), default=0.0)
    quality.append(_quality("Smallest theme", smallest, 0.03, pct=True))

    heldout = [g for g in golden if g["split"] == "heldout"]
    gold = [g["theme_id"] for g in heldout]
    scored = ThemeClassifier(taxonomy, config, offline_embedder).classify(
        [by_key[g["review_key"]] for g in heldout]
    )
    pred = [c.theme_id for c in scored]
    labels = [t.theme_id for t in taxonomy.themes] + [OTHER_THEME]
    macro = f1_score(gold, pred, labels=labels, average="macro", zero_division=0)
    quality.append(_quality("Macro-F1", macro, 0.75, 0.65))
    per_theme = f1_score(gold, pred, labels=labels[:-1], average=None, zero_division=0)
    for label, value in zip(labels[:-1], per_theme, strict=True):
        quality.append(_quality(f"F1: {label}", float(value), 0.60))
    quality.append(_quality("Classifier-label kappa", cohen_kappa_score(gold, pred), 0.6))

    assigned = {a.review_key: a.theme_id for a in assignments}
    precisions = []
    for theme in themes[: config.top_themes]:
        hits = [
            g["theme_id"] == theme.theme_id
            for g in heldout
            if assigned[g["review_key"]] == theme.theme_id
        ]
        precisions.append((theme.theme_id, sum(hits) / len(hits) if hits else 0.0, len(hits)))
    gates.append(
        GateResult(
            "Top-3 theme precision (held-out labels)",
            ", ".join(f"{t} {p:.0%} (n={n})" for t, p, n in precisions),
            "≥ 80% per top-3 theme",
            bool(precisions) and all(p >= 0.8 for _, p, _ in precisions),
        )
    )

    similarity = _max_centroid_similarity(result)
    quality.append(
        QualityResult(
            "Max centroid similarity",
            f"{similarity:.3f}",
            "< 0.85",
            "—",
            "met" if similarity < 0.85 else "below target",
        )
    )

    top3 = [[t.label for t in r.themes[:3]] for r in runs]
    stable = all(t == top3[0] for t in top3) and top3[0] == [t.label for t in themes[:3]]
    gates.append(
        GateResult(
            "Top-3 stability",
            "identical" if stable else "changed",
            "Identical top-3 labels and order in 3 runs",
            stable,
        )
    )
    base = [a.theme_id for a in runs[0].assignments]
    ari = min(adjusted_rand_score(base, [a.theme_id for a in r.assignments]) for r in runs[1:])
    quality.append(_quality("Assignment stability (ARI)", ari, 1.0))

    before = {t.theme_id for t in previous.themes}
    after = {t.theme_id for t in result.themes}
    continuity = len(before & after) / len(before) if before else 0.0
    quality.append(_quality("Week-over-week continuity", continuity, 0.80, pct=True))

    gates.append(
        _pytest_gate(
            root,
            "Ranking math",
            "Exact match",
            "tests/test_rank.py::test_ranking_matches_hand_computed_fixture",
        )
    )
    gates.append(GateResult("No LLM calls", offline_detail, "Completes offline", offline_ok))
    quality.append(
        QualityResult(
            "Analysis time",
            f"{elapsed:.0f}s",
            "< 5 minutes",
            "—",
            "met" if elapsed < 300 else "below target",
        )
    )
    gates.append(
        _pytest_gate(
            root,
            "PII in emerging-issue terms",
            "0 PII terms listed",
            "tests/test_themes.py::test_other_terms_exclude_pii",
        )
    )

    examples = {e for t in taxonomy.themes for e in t.examples} | set(taxonomy.generic_examples)
    leaked = sum(g["text"] in examples for g in golden)
    gates.append(GateResult("Golden reviews absent from examples", str(leaked), "0", leaked == 0))

    blockers = [q.metric for q in quality if q.status == "below minimum"]
    notes = [
        f"Top themes on the snapshot: {', '.join(top3[0])}.",
        "Dropped candidates: " + (", ".join(t.label for t in result.dropped) or "none") + ".",
        "Top-3 precision is measured on the held-out golden labels after the 5-theme cap, "
        "so reviews reassigned from dropped candidates count against it. "
        "The planned 30-per-theme human sample is still pending.",
    ]
    return write_report(
        root,
        2,
        gates,
        quality,
        datasets="play_snapshot v2, golden_themes v1",
        human_review=(
            "Pending: a second labeler for the first 50 golden reviews (human-human kappa), "
            "the 30-per-theme top-3 precision sample, and the label quality, distinctness, "
            "relevance, and ranking sanity rubrics."
        ),
        notes=notes,
        model=f"taxonomy {taxonomy.version}, embeddings {offline_embedder.model}",
        extra=_confusion_md(labels, gold, pred),
        blockers=blockers,
    )
