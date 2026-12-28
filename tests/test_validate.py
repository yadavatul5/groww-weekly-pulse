from __future__ import annotations

from pathlib import Path

import pytest
from compose_helpers import RUN, FakeLLM, seed_run

from pulse.compose.composer import compose, context_for, load_run
from pulse.compose.validate import ValidationContext, validate
from pulse.models import PulseNote
from pulse.render.renderer import count_words, render_markdown


@pytest.fixture
def valid(project: Path) -> tuple[PulseNote, ValidationContext]:
    settings = seed_run(project)
    note = compose(settings, RUN, FakeLLM()).note
    return note, context_for(settings, load_run(settings, RUN))


def failures(note: PulseNote, ctx: ValidationContext) -> list[str]:
    return [c.name for c in validate(note, ctx).failures]


def test_valid_note_passes(valid) -> None:
    note, ctx = valid
    assert failures(note, ctx) == []


def test_paraphrased_quote_fails(valid) -> None:
    note, ctx = valid
    note.quotes[0].text = "Withdrawals are always delayed by a day."
    assert failures(note, ctx) == ["verbatim_quotes"]


def test_quote_from_another_theme_fails(valid) -> None:
    note, ctx = valid
    note.quotes[0], note.quotes[1] = note.quotes[1], note.quotes[0]
    assert failures(note, ctx) == ["verbatim_quotes"]


def test_word_limit_feedback_names_overage(valid) -> None:
    note, ctx = valid
    extra = 260 - count_words(render_markdown(note))
    note.actions[0].detail += " more" * extra
    report = validate(note, ctx)
    assert report.word_count == 260
    assert [c.name for c in report.failures] == ["word_count"]
    assert "shorten by 10 words" in report.feedback()


def test_pii_in_quote_fails(valid) -> None:
    note, ctx = valid
    review = ctx.reviews[note.quotes[0].review_key]
    review.text = "My withdrawal is stuck, call me on 9876543210 please."
    note.quotes[0].text = review.text
    report = validate(note, ctx)
    assert report.failed("no_pii").quotes == [0]


def test_pii_in_prose_fails(valid) -> None:
    note, ctx = valid
    note.actions[1].detail = "Email help@example.com about this."
    assert failures(note, ctx) == ["no_pii"]


def test_wrong_percentage_fails(valid) -> None:
    note, ctx = valid
    ctx.themes[0].volume_share = 0.31
    note.themes[0].share_pct = 31
    note.themes[0].one_liner = "40% of users see delayed withdrawals"
    assert failures(note, ctx) == ["numbers"]


def test_wrong_share_and_count_fail(valid) -> None:
    note, ctx = valid
    note.themes[1].share_pct += 1
    assert failures(note, ctx) == ["numbers"]
    note.themes[1].share_pct -= 1
    note.actions[0].detail = "Follow up with 900 users."
    assert failures(note, ctx) == ["numbers"]


def test_percentage_inside_verbatim_quote_is_allowed(valid) -> None:
    note, ctx = valid
    review = ctx.reviews[note.quotes[0].review_key]
    review.text = "I lost 5% of my money waiting for this withdrawal to arrive."
    note.quotes[0].text = review.text
    assert failures(note, ctx) == []


def test_action_outside_top_themes_fails(valid) -> None:
    note, ctx = valid
    note.actions[2].theme_label = "Customer support"
    assert failures(note, ctx) == ["action_themes"]


def test_wrong_counts_fail(valid) -> None:
    note, ctx = valid
    broken = note.model_copy(update={"actions": note.actions[:2]})
    assert failures(broken, ctx) == ["counts"]


def test_too_many_run_themes_fail(valid) -> None:
    note, ctx = valid
    extra = [
        ctx.themes[0].model_copy(update={"theme_id": f"x{i}", "rank": 4 + i}) for i in range(5)
    ]
    ctx.themes = [*ctx.themes, *extra]
    assert failures(note, ctx) == ["theme_count"]


def test_eval_note_datasets() -> None:
    from conftest import REPO_ROOT

    from pulse.evaluation_phase3 import load_case

    data = REPO_ROOT / "evals" / "data"
    if not (data / "bad_notes.v1").is_dir():
        pytest.skip("eval datasets are kept locally")
    for path in sorted((data / "bad_notes.v1").glob("*.json")):
        note, ctx, defect = load_case(path)
        assert failures(note, ctx) == [defect], path.name
    for path in sorted((data / "good_notes.v1").glob("*.json")):
        note, ctx, _ = load_case(path)
        assert failures(note, ctx) == [], path.name
