"""Phase 4 evaluation: MCP delivery."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from pulse.config import load_settings
from pulse.doctor import check_mcp
from pulse.evaluation import GateResult, QualityResult, _pytest_gate, write_report
from pulse.store.db import session

TESTS = "tests/test_deliver_mcp.py"
PHASE4_GATES = (
    ("Doc content and email correctness", "Correct", ("test_delivery_sequence_and_arguments",)),
    ("Idempotency", "1 append and 1 email", ("test_reruns_do_not_duplicate",)),
    (
        "Partial-failure safety",
        "Resumes without duplicates",
        ("test_partial_failure_resumes_with_email",),
    ),
    ("Unknown outcomes are not retried", "Blocked", ("test_unknown_outcome_blocks_retry",)),
    ("Doctor coverage", "Missing tool named", ("test_doctor_reports_missing_tool",)),
)

_GOOGLE_API = re.compile(
    r"googleapis\.com|googleapiclient|google_auth_oauthlib|google\.oauth2|google-api-python-client"
)
_SECRETS = re.compile(
    r"ya29\.[\w-]{20,}|1//0[\w-]{20,}|GOCSPX-[\w-]{10,}|AIza[\w-]{30,}|gsk_[\w]{20,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\"refresh_token\"\s*:"
)


def _files(root: Path) -> list[Path]:
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return [root / line for line in proc.stdout.splitlines() if (root / line).is_file()]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def google_api_hits(root: Path) -> list[str]:
    paths = [root / "pyproject.toml", *(root / "pulse").rglob("*.py")]
    return [
        str(p.relative_to(root))
        for p in paths
        if p.name != Path(__file__).name and _GOOGLE_API.search(_read(p))
    ]


def secret_hits(root: Path) -> list[str]:
    secrets = load_settings(root).secrets
    known = [
        value.get_secret_value()
        for value in (secrets.mcp_token(), *(secrets.llm_key(p) for p in ("groq", "openai")))
        if value is not None and len(value.get_secret_value()) >= 16
    ]
    hits = []
    for path in _files(root):
        if path.name == Path(__file__).name:
            continue
        text = _read(path)
        if _SECRETS.search(text) or any(value in text for value in known):
            hits.append(str(path.relative_to(root)))
    return hits


def evaluate_phase4(root: Path) -> tuple[Path, bool]:
    settings = load_settings(root)
    gates = [
        _pytest_gate(root, metric, threshold, *(f"{TESTS}::{name}" for name in names))
        for metric, threshold, names in PHASE4_GATES
    ]
    gates.append(_pytest_gate(root, "Delivery tests", "All pass", TESTS, "tests/test_doctor.py"))

    api = google_api_hits(root)
    gates.append(GateResult("MCP-only integration", f"{len(api)} hits", "0 hits", not api))
    leaks = secret_hits(root)
    gates.append(GateResult("No credentials in repo", f"{len(leaks)} findings", "0", not leaks))

    mcp = check_mcp(settings)
    gates.append(GateResult("Live MCP server", mcp.detail, "Connected, tools mapped", mcp.ok))

    notes = [f"Google API reference in {p}." for p in api]
    notes += [f"Possible secret in {p}." for p in leaks]
    quality: list[QualityResult] = []
    blockers: list[str] = []

    with session(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT run_id, doc_url, manifest_json FROM runs WHERE status = 'delivered' "
            "ORDER BY run_id DESC"
        ).fetchall()
    if rows:
        run_id, doc_url, manifest = rows[0]
        seconds = (json.loads(manifest or "{}").get("delivery") or {}).get("seconds")
        if seconds is not None:
            status = "met" if seconds < 60 else "below target"
            quality.append(QualityResult("Delivery time", f"{seconds}s", "< 60 s", "—", status))
        notes.append(f"Latest delivered run: {run_id} ({doc_url}).")
    else:
        blockers.append("live delivery")
        notes.append("No run has been delivered yet. Run `pulse deliver --run <id>`.")

    return write_report(
        root,
        4,
        gates,
        quality,
        human_review="Pending: check the appended pulse in the Google Doc and the email in Gmail.",
        notes=notes,
        blockers=blockers,
    )
