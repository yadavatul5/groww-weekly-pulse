from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path

import pytest
from analysis_helpers import review
from compose_helpers import FIXTURES, RUN, FakeLLM, recorded, seed_run
from typer.testing import CliRunner

from pulse.analysis.actions import summarize_themes
from pulse.cli import app
from pulse.compose.composer import (
    ComposeError,
    _members,
    compose,
    load_run,
    period_label,
    trend,
    week_label,
)
from pulse.config import load_settings, load_taxonomy
from pulse.llm.client import LLMError
from pulse.process.pii import detect_pii
from pulse.run import Window
from pulse.store.db import session
from pulse.store.reviews import load_reviews

runner = CliRunner()


def status(settings) -> tuple[str, dict]:
    with session(settings.db_path) as conn:
        row = conn.execute("SELECT status, manifest_json FROM runs WHERE run_id = ?", (RUN,))
        value, manifest = row.fetchone()
    return value, json.loads(manifest)


def long_prose() -> dict:
    prose = copy.deepcopy(recorded()["ComposeProse"])
    for item in prose["themes"]:
        item["detail"] += " again" * 40
    return prose


def test_compose_matches_snapshot(project: Path) -> None:
    settings = seed_run(project)
    result = compose(settings, RUN, FakeLLM())
    assert (result.directory / "pulse.md").read_text() == (
        FIXTURES / "pulse_snapshot.md"
    ).read_text()
    email = (result.directory / "email.txt").read_text()
    assert email.startswith(f"Subject: Groww Weekly Pulse — {RUN}")
    doc = json.loads((result.directory / "doc.json").read_text())
    assert doc["title"] == f"Groww Weekly Pulse — {RUN}"
    state, manifest = status(settings)
    assert state == "validated"
    assert manifest["llm"]["tokens"] == 300
    assert manifest["validation"]["attempts"] == 1


def test_llm_input_masks_pii(project: Path) -> None:
    phone = "9876543210"
    text = f"My withdrawal is stuck and delayed, call me on {phone} to fix this withdrawal."
    named = "Rahul here and my withdrawal has been delayed for many days now."
    settings = seed_run(
        project,
        [
            (review("phone", text, 1, pii=True), "money_account"),
            (review("named", named, 1, pii=True), "money_account"),
        ],
    )
    llm = FakeLLM()
    compose(settings, RUN, llm)
    for _, prompt in llm.prompts:
        assert phone not in prompt
        assert "Rahul" not in prompt
        assert not detect_pii(prompt).pii_flag
    assert "[redacted]" in llm.calls("ActionIdeas")[0]
    with session(settings.db_path) as conn:
        stored = {r.review_key: r.text for r in load_reviews(conn)}
    assert stored["phone"] == text


def test_excerpts_favour_negative_and_mixed_reviews(project: Path) -> None:
    praise = [
        (
            review(f"g{i}", f"The withdrawal process is great and smooth for me number {i}.", 5),
            "money_account",
        )
        for i in range(8)
    ]
    settings = seed_run(project, praise)
    data = load_run(settings, RUN)
    summaries = summarize_themes(
        data.top, _members(settings, data), load_taxonomy(settings), data.window.end
    )
    money = next(s for s in summaries if s.theme_id == "money_account")
    assert len(money.excerpts) == 6
    assert all(e.rating <= 3 for e in money.excerpts)


def test_retry_with_feedback_then_success(project: Path) -> None:
    settings = seed_run(project)
    llm = FakeLLM({"ComposeProse": [long_prose()]})
    result = compose(settings, RUN, llm)
    assert result.attempts == 2
    assert "shorten by" in llm.calls("ComposeProse")[1]


def test_bad_actions_are_regenerated(project: Path) -> None:
    settings = seed_run(project)
    bad = copy.deepcopy(recorded()["ActionIdeas"])
    bad["actions"][0]["theme_id"] = "support"
    llm = FakeLLM({"ActionIdeas": [bad]})
    assert compose(settings, RUN, llm).attempts == 2
    assert len(llm.calls("ActionIdeas")) == 2


def test_failure_after_three_attempts(project: Path) -> None:
    settings = seed_run(project)
    compose(settings, RUN, FakeLLM())
    llm = FakeLLM({"ComposeProse": [long_prose()] * 3})
    with pytest.raises(ComposeError, match="failure.md"):
        compose(settings, RUN, llm)
    directory = project / "out" / RUN
    assert "Attempt 3" in (directory / "failure.md").read_text()
    assert not (directory / "pulse.md").exists()
    assert status(settings)[0] == "failed"


def test_llm_error_marks_run_failed(project: Path) -> None:
    settings = seed_run(project)
    with pytest.raises(ComposeError, match="down"):
        compose(settings, RUN, FakeLLM({"QuotePicks": [LLMError("down")]}))
    assert status(settings)[0] == "failed"


def test_compose_requires_analysis(project: Path) -> None:
    with pytest.raises(ComposeError, match="pulse analyze"):
        compose(load_settings(project), RUN, FakeLLM())


def test_labels() -> None:
    assert week_label("2026-W52") == "Week of 21–27 Dec 2026"
    assert week_label("2026-W53") == "Week of 28 Dec 2026–3 Jan 2027"
    assert week_label("2026-W49") == "Week of 30 Nov–6 Dec 2026"
    span = Window(date(2026, 10, 5), date(2026, 12, 27))
    assert period_label(span, 1842) == (
        "Reviews analysed: 5 Oct – 27 Dec 2026 · n=1,842 · English Play Store reviews, 8+ words"
    )
    assert [trend(d) for d in (None, 0.02, -0.02, 0.0)] == [None, "up", "down", "flat"]


def test_cli_compose_and_preview(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_run(project)
    missing = runner.invoke(app, ["preview", "--run", RUN])
    assert missing.exit_code == 1 and "pulse compose" in missing.output

    fake = FakeLLM()
    fake.limiter = None
    fake.close = lambda: None
    monkeypatch.setattr("pulse.llm.client.build_client", lambda *a, **k: fake)
    result = runner.invoke(app, ["compose", "--run", RUN])
    assert result.exit_code == 0, result.output
    assert "Validated on attempt 1" in result.output

    shown = runner.invoke(app, ["preview", "--run", RUN])
    assert shown.exit_code == 0, shown.output
    assert "# Groww Weekly Pulse" in shown.output
    assert "Word count:" in shown.output
    assert shown.output.count("[PASS]") == 7


def test_cli_compose_without_key(project: Path) -> None:
    seed_run(project)
    (project / ".env").unlink()
    result = runner.invoke(app, ["compose", "--run", RUN])
    assert result.exit_code == 1 and "GROQ_API_KEY" in result.output


def test_actions_and_prose_share_focus_and_quote(project: Path) -> None:
    settings = seed_run(project)
    llm = FakeLLM()
    note = compose(settings, RUN, llm).note
    for name in ("ActionIdeas", "ComposeProse"):
        prompt = llm.calls(name)[0]
        assert "Focus topic: withdrawals" in prompt
        for quote in note.quotes:
            assert f'Featured quote: "{quote.text}"' in prompt
