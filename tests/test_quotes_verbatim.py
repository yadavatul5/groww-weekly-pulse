from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from analysis_helpers import review
from compose_helpers import FakeLLM

from pulse.analysis.quotes import (
    Candidate,
    QuoteError,
    best_excerpt,
    describe_reviews,
    excerpt_body,
    quote_candidates,
    score_candidate,
    select_quotes,
    shorten_quote,
    slice_quote,
    snap,
    theme_matcher,
    word_count,
)
from pulse.analysis.topics import focus_topic
from pulse.config import load_settings, load_taxonomy
from pulse.models import Theme
from pulse.process.pii import masked

END = date(2026, 12, 27)
THEME = Theme(
    run_id="r", theme_id="charges", label="Charges & brokerage", avg_rating=2.0, neg_share=0.6
)


@pytest.fixture
def taxonomy(project: Path):
    return load_taxonomy(load_settings(project))


def candidate(text: str, taxonomy) -> Candidate:
    member = describe_reviews("charges", [(review("k", text), 0.9)], taxonomy)[0]
    return Candidate("t1c1", "charges", member, 1.0, masked(text))


def test_candidates_filter_pii_and_length(taxonomy) -> None:
    good = "Brokerage charges are far too high for small investors like me."
    members = describe_reviews(
        "charges",
        [
            (review("good", good), 0.9),
            (review("pii", good, pii=True), 0.9),
            (review("long", "brokerage " * 61), 0.9),
            (review("short", "brokerage too high"), 0.9),
        ],
        taxonomy,
    )
    assert [c.review.review_key for c in quote_candidates(THEME, members, END, "c")] == ["good"]


def test_complaint_inside_positive_review_beats_praise(taxonomy) -> None:
    praise, mixed = describe_reviews(
        "charges",
        [
            (review("a", "The brokerage on this app is great and I really love using it.", 5), 0.9),
            (
                review(
                    "b", "Great app, but the brokerage charges are too high for small trades.", 5
                ),
                0.9,
            ),
        ],
        taxonomy,
    )
    assert mixed.complaint and mixed.mixed and not praise.complaint
    from collections import Counter

    assert score_candidate(mixed, THEME, END, Counter()) > score_candidate(
        praise, THEME, END, Counter()
    )


def test_offset_slice_is_verbatim_with_ellipsis_at_cuts(taxonomy) -> None:
    text = "I like the app. Brokerage charges are too high for small investors. Please fix it."
    start = text.index("Brokerage")
    end = text.index(" Please")
    quote = slice_quote(candidate(text, taxonomy), start, end)
    assert quote.text == "…Brokerage charges are too high for small investors.…"
    assert excerpt_body(quote.text) in text


def test_full_review_has_no_ellipsis(taxonomy) -> None:
    text = "Brokerage charges are too high for small investors like me."
    assert slice_quote(candidate(text, taxonomy), 0, len(text)).text == text


def test_snap_moves_to_word_boundaries() -> None:
    text = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen"
    start, end = snap(text, 21, 61)
    assert text[start:end].split()[0] in text.split()
    assert text[start:end].split()[-1] in text.split()


def test_invalid_offsets_fall_back_to_a_local_excerpt(taxonomy) -> None:
    text = "Brokerage charges are too high for small investors like me."
    assert slice_quote(candidate(text, taxonomy), 50, 10).text == text


def test_long_excerpts_are_trimmed(taxonomy) -> None:
    text = " ".join(["word"] * 20 + ["brokerage"] + ["charges"] * 20)
    start, end = best_excerpt(text, theme_matcher(taxonomy, "charges"), 15)
    assert word_count(text[start:end]) == 15
    assert "brokerage" in text[start:end]


def test_shorten_quote_stays_verbatim(taxonomy) -> None:
    text = "Brokerage is too high for me. The fees are unclear on every single order I place."
    quote = slice_quote(candidate(text, taxonomy), 0, len(text))
    short = shorten_quote(quote, text, 12)
    assert word_count(excerpt_body(short.text)) <= 12
    assert excerpt_body(short.text) in text


def test_masked_offsets_map_back() -> None:
    text = "Call 9876543210 about my brokerage charges today"
    copy = masked(text)
    assert "9876543210" not in copy.text
    offset = copy.text.index("brokerage")
    assert copy.to_original(offset) == text.index("brokerage")


@pytest.mark.parametrize("pii", ["9876543210", "someone@example.com"])
def test_pii_in_quote_moves_to_next_candidate(taxonomy, pii: str) -> None:
    dirty = review("dirty", f"Brokerage charges are too high, contact me at {pii} about this.")
    clean = review("clean", "The brokerage fees on every order are too high for me.")
    members = {"charges": describe_reviews("charges", [(dirty, 1.0), (clean, 0.5)], taxonomy)}
    candidates = quote_candidates(
        THEME, members["charges"], END, "t1c", matcher=theme_matcher(taxonomy, "charges")
    )
    target = next(c for c in candidates if c.review.review_key == "dirty")
    llm = FakeLLM(
        {
            "QuotePicks": [
                {
                    "picks": [
                        {
                            "candidate_id": target.candidate_id,
                            "start": 0,
                            "end": len(target.sent.text),
                        }
                    ]
                }
            ]
        }
    )
    selection = select_quotes(llm, [THEME], members, taxonomy, END)
    assert selection.quotes["charges"].review_key == "clean"
    prompt = llm.calls("QuotePicks")[0]
    assert pii not in prompt and "[redacted]" in prompt


def test_no_candidates_raises(taxonomy) -> None:
    members = {
        "charges": describe_reviews("charges", [(review("a", "x " * 10, pii=True), 1.0)], taxonomy)
    }
    with pytest.raises(QuoteError):
        select_quotes(FakeLLM(), [THEME], members, taxonomy, END)


def test_focus_topic_groups_variants(taxonomy) -> None:
    texts = [
        "My withdrawal is delayed again and I need the money today.",
        "I cannot withdraw my funds on weekends at all.",
        "Withdrawals take far too long to reach my bank.",
        "KYC verification failed twice and my account is stuck.",
        "The KYC step keeps failing for me every day.",
    ]
    members = describe_reviews(
        "money_account", [(review(str(i), t, 1), 0.9) for i, t in enumerate(texts)], taxonomy
    )
    focus = focus_topic("money_account", members)
    assert focus is not None and focus.label == "withdrawals" and focus.mentions == 3
    assert focus_topic("money_account", members[:1]) is None


def test_focused_candidates_prefer_low_ratings_on_topic(taxonomy) -> None:
    rows = [
        (review(f"low{i}", f"Brokerage is too high for my small trades number {i}.", 1), 0.8)
        for i in range(5)
    ]
    rows += [
        (review("high", "Great app, but the brokerage charges are too high for me.", 5), 1.0),
        (review("other", "The GST and taxes on my contract note are confusing.", 1), 1.0),
    ]
    members = describe_reviews("charges", rows, taxonomy)
    focus = focus_topic("charges", members)
    assert focus is not None and focus.label == "brokerage"
    keys = [c.review.review_key for c in quote_candidates(THEME, members, END, "c", focus=focus)]
    assert sorted(keys) == [f"low{i}" for i in range(5)]


def test_off_topic_excerpt_is_recut_around_focus(taxonomy) -> None:
    lead = "I have used this app for three years now."
    rows = [
        (review(f"r{i}", f"{lead} Brokerage is too high for small trades.", 1), 0.9)
        for i in range(4)
    ]
    members = {"charges": describe_reviews("charges", rows, taxonomy)}
    pick = {"candidate_id": "t1c1", "start": 0, "end": len(lead)}
    llm = FakeLLM({"QuotePicks": [{"picks": [pick]}]})
    quote = select_quotes(llm, [THEME], members, taxonomy, END).quotes["charges"]
    assert "Brokerage" in quote.text
