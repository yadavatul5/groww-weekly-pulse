"""Phase 3 evaluation: pulse composition."""

from __future__ import annotations

import json
import shutil
import statistics
import tempfile
from datetime import timedelta
from pathlib import Path

from pulse.compose.validate import CHECKS, ValidationContext, validate
from pulse.config import LLM_KEY_VARS, load_settings
from pulse.evaluation import GateResult, QualityResult, _pytest_gate, write_report
from pulse.evaluation_phase1 import _jsonl
from pulse.models import Action, PulseNote, Quote, Review, Theme, ThemeLine
from pulse.prompts import PROMPT_VERSIONS

LIVE_RUNS = 10

_GATE_NAMES = {
    "counts": ("Section counts", "100%"),
    "word_count": ("Word count", "≤ 250"),
    "verbatim_quotes": ("Verbatim quotes and quote–theme alignment", "100%"),
    "no_pii": ("PII in output", "0 hits"),
    "action_themes": ("Action–theme links", "100%"),
    "theme_count": ("Theme count", "≤ 7"),
    "numbers": ("Number faithfulness", "100%"),
}


def load_case(path: Path) -> tuple[PulseNote, ValidationContext, str | None]:
    case = json.loads(path.read_text(encoding="utf-8"))
    raw = case["note"]
    note = PulseNote.model_construct(
        week_label=raw["week_label"],
        period=raw["period"],
        themes=[ThemeLine(**t) for t in raw["themes"]],
        quotes=[Quote(**q) for q in raw["quotes"]],
        actions=[Action(**a) for a in raw["actions"]],
    )
    ctx = ValidationContext(
        case["run_id"],
        [Theme(**t) for t in case["themes"]],
        {r["review_key"]: Review(**r) for r in case["reviews"]},
        case["assignments"],
    )
    return note, ctx, case.get("defect")


def _live(root: Path, runs: int) -> list[dict]:
    from pulse.analysis.embed import SentenceTransformerEmbedder
    from pulse.analysis.themes import analyze
    from pulse.compose.composer import ComposeError, compose
    from pulse.llm.client import LLMError, build_client
    from pulse.run import run_id, week_start, window
    from pulse.store.db import session
    from pulse.store.reviews import upsert_reviews
    from pulse.store.themes import save_analysis

    settings = load_settings(root)
    snapshot = [Review(**r) for r in _jsonl(root / "evals/data/play_snapshot.v2.jsonl")]
    rid = run_id(max(r.review_date for r in snapshot))
    span = window(week_start(rid) + timedelta(days=6), settings.pulse.window.weeks)
    outcomes: list[dict] = []
    # The client keeps its usage ledger in the project database, so limits still apply.
    client = build_client(settings)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            shutil.copytree(root / "config", tmp_root / "config")
            temp = load_settings(tmp_root)
            with session(temp.db_path) as conn:
                upsert_reviews(conn, snapshot)
                save_analysis(conn, rid, span, [], [], {})
            analyze(temp, rid, SentenceTransformerEmbedder(settings.pulse.analysis.embedding_model))
            for i in range(runs):
                before = client.tokens_used
                try:
                    result = compose(temp, rid, client)
                except (ComposeError, LLMError) as exc:
                    outcomes.append({"passed": False, "error": str(exc)})
                    if "limit" in str(exc) or "API key" in str(exc):
                        break
                    continue
                saved = root / "out" / "eval-phase3" / f"run-{i + 1:02d}.md"
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(result.directory / "pulse.md", saved)
                outcomes.append(
                    {
                        "passed": True,
                        "attempts": result.attempts,
                        "tokens": client.tokens_used - before,
                        "words": result.report.word_count,
                        "checks": {c.name: c.passed for c in result.report.checks},
                    }
                )
    finally:
        client.close()
    return outcomes


def evaluate_phase3(root: Path, runs: int = 0) -> tuple[Path, bool]:
    settings = load_settings(root)
    llm = settings.pulse.llm
    data = root / "evals" / "data"
    gates: list[GateResult] = []
    quality: list[QualityResult] = []
    notes: list[str] = []

    bad = sorted((data / "bad_notes.v1").glob("*.json"))
    caught = 0
    for path in bad:
        note, ctx, defect = load_case(path)
        failed = [c.name for c in validate(note, ctx).failures]
        if failed == [defect]:
            caught += 1
        else:
            notes.append(f"{path.name}: expected {defect}, got {failed or 'a pass'}.")
    gates.append(
        GateResult(
            "Defect recall",
            f"{caught}/{len(bad)}",
            "100% with the correct reason",
            bool(bad) and caught == len(bad),
        )
    )

    good = sorted((data / "good_notes.v1").glob("*.json"))
    rejected = 0
    for path in good:
        note, ctx, _ = load_case(path)
        report = validate(note, ctx)
        if not report.passed:
            rejected += 1
            notes.append(f"{path.name}: {'; '.join(c.detail for c in report.failures)}.")
    rate = rejected / len(good) if good else 1.0
    quality.append(
        QualityResult(
            "False-reject rate",
            f"{rate:.1%} ({rejected}/{len(good)})",
            "≤ 5%",
            "—",
            "met" if rate <= 0.05 else "below target",
        )
    )

    gates.append(
        _pytest_gate(
            root,
            "PII masking in LLM input",
            "0 unmasked PII spans",
            "tests/test_compose.py::test_llm_input_masks_pii",
        )
    )
    gates.append(
        _pytest_gate(
            root,
            "Composition and guardrail tests",
            "All pass",
            "tests/test_compose.py",
            "tests/test_validate.py",
            "tests/test_quotes_verbatim.py",
            "tests/test_llm.py",
        )
    )

    pending = []
    if runs and settings.secrets.llm_key(llm.provider):
        outcomes = _live(root, runs)
        passed = [o for o in outcomes if o["passed"]]
        for name in CHECKS:
            metric, threshold = _GATE_NAMES[name]
            hits = sum(o["checks"][name] for o in passed)
            gates.append(
                GateResult(
                    metric, f"{hits}/{len(passed)}", threshold, bool(passed) and hits == len(passed)
                )
            )
        final = len(passed) / len(outcomes)
        gates.append(GateResult("Final pass rate", f"{final:.0%}", "≥ 95%", final >= 0.95))
        first = sum(o["attempts"] == 1 for o in passed) / len(outcomes)
        status = "met" if first >= 0.8 else "below target" if first >= 0.6 else "below minimum"
        quality.append(
            QualityResult("First-attempt pass rate", f"{first:.0%}", "≥ 80%", "≥ 60%", status)
        )
        if passed:
            tokens = statistics.mean(o["tokens"] for o in passed)
            quality.append(
                QualityResult(
                    "Tokens per run", f"{tokens:,.0f}", "Record a baseline", "—", "reported"
                )
            )
        notes += [f"Failed run: {o['error']}" for o in outcomes if not o["passed"]]
        notes.append("Generated notes are saved in `out/eval-phase3/`.")
    else:
        reason = (
            f"{LLM_KEY_VARS[llm.provider]} is not set"
            if not settings.secrets.llm_key(llm.provider)
            else "live runs were not requested"
        )
        pending.append("live pass-rate runs")
        notes.append(
            f"Live pass-rate evaluation not run ({reason}). "
            f"Use `pulse eval --phase 3 --runs {LIVE_RUNS}`; each run spends LLM tokens."
        )

    blockers = [q.metric for q in quality if q.status == "below minimum"] + pending
    return write_report(
        root,
        3,
        gates,
        quality,
        datasets="bad_notes v1, good_notes v1, play_snapshot v2",
        human_review=(
            "Pending: rubric scores for quotes, actions, one-liner faithfulness, and "
            "scannability on at least 3 generated notes."
        ),
        notes=notes,
        model=f"{llm.provider} {llm.model}",
        blockers=blockers,
        prompts=", ".join(f"{k} {v}" for k, v in PROMPT_VERSIONS.items()),
    )
