from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from pulse.models import Action, PulseNote, Quote, RawReview, ThemeLine


def note(count: int = 3) -> PulseNote:
    return PulseNote(
        week_label="Week of 21–27 Dec 2026",
        period="Reviews analysed",
        themes=[ThemeLine(label=f"T{i}", share_pct=10, one_liner="x") for i in range(count)],
        quotes=[Quote(text="q", source="Play Store", rating=2, review_key="k") for _ in range(3)],
        actions=[Action(title="a", detail="d", theme_label="T0") for _ in range(3)],
    )


def test_pulse_note_requires_three_themes() -> None:
    assert len(note().themes) == 3
    with pytest.raises(ValidationError):
        note(2)


def test_raw_review_rejects_identity_fields() -> None:
    with pytest.raises(ValidationError):
        RawReview(
            source="play_store",
            source_review_id="1",
            text="fine",
            date=date(2026, 12, 1),
            userName="someone",
        )
