"""Automated evaluation gates for `pulse eval`."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from pulse.run import local_date

# (metric, threshold, test file)
PHASE0_GATES = (
    ("Invalid config rejected", "100% rejected with a clear error", "tests/test_config.py"),
    ("run_id / window correctness", "100% match", "tests/test_run.py"),
    ("Schema has no identity columns", "0 matches", "tests/test_db.py"),
    ("pulse doctor accuracy", "100% correct diagnosis", "tests/test_doctor.py"),
)


@dataclass(frozen=True)
class GateResult:
    metric: str
    result: str
    threshold: str
    passed: bool


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=root, capture_output=True, text=True, check=False
    )


def _pytest_gate(root: Path, metric: str, threshold: str, *targets: str) -> GateResult:
    proc = _run(root, "pytest", "-p", "no:cacheprovider", *targets)
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    summary = lines[-1].strip("= ") if lines else "no output"
    return GateResult(metric, summary, threshold, proc.returncode == 0)


def _git_sha(root: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True
    )
    return proc.stdout.strip() if proc.returncode == 0 else "uncommitted"


def evaluate_phase0(root: Path) -> tuple[Path, bool]:
    results = [
        _pytest_gate(root, metric, threshold, target) for metric, threshold, target in PHASE0_GATES
    ]

    lint = _run(root, "ruff", "check", "--no-cache", ".")
    lint_result = "clean" if lint.returncode == 0 else "lint errors"
    results.append(GateResult("Lint (ruff)", lint_result, "Clean", lint.returncode == 0))
    results.append(_pytest_gate(root, "Tests (pytest)", "Clean"))

    return write_report(root, 0, results)


@dataclass(frozen=True)
class QualityResult:
    metric: str
    result: str
    target: str
    minimum: str
    status: str


def write_report(
    root: Path,
    phase: int,
    results: list[GateResult],
    quality: list[QualityResult] | None = None,
    datasets: str = "n/a",
    human_review: str | None = None,
    notes: list[str] | None = None,
    model: str = "n/a",
    extra: str = "",
    blockers: list[str] | None = None,
    prompts: str = "n/a",
) -> tuple[Path, bool]:
    passed = all(r.passed for r in results) and not blockers
    today = local_date().isoformat()
    rows = "\n".join(
        f"| {r.metric} | {r.result} | {r.threshold} | {'yes' if r.passed else 'no'} |"
        for r in results
    )
    failed = [r.metric for r in results if not r.passed] + list(blockers or [])
    items = [f"Fix failing gate: {name}" for name in failed] + list(notes or [])
    findings = "\n".join(f"- {item}" for item in items) or "- None"
    if failed:
        decision = f"no ({', '.join(failed)})"
    elif human_review:
        decision = "pending human review"
    else:
        decision = "yes"

    if quality:
        quality_md = (
            "| Metric | Result | Target | Min | Status |\n|---|---|---|---|---|\n"
            + "\n".join(
                f"| {q.metric} | {q.result} | {q.target} | {q.minimum} | {q.status} |"
                for q in quality
            )
        )
    else:
        quality_md = f"None for Phase {phase}."
    human_md = f"\n## Human review\n{human_review}\n" if human_review else ""

    report = root / "evals" / "reports" / f"{today}-phase{phase}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        f"""# Eval report — Phase {phase} — {today}
Code version: {_git_sha(root)} · Prompts: {prompts} · Model: {model} · Dataset versions: {datasets}

## Gates
| Metric | Result | Threshold | Pass |
|---|---|---|---|
{rows}

## Quality metrics
{quality_md}
{extra}{human_md}
## Findings and follow-ups
{findings}

## Decision
Phase {phase} closed: {decision}
""",
        encoding="utf-8",
    )
    return report, passed
