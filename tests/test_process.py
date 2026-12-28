from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pulse.models import RawReview
from pulse.process.dedupe import dedupe, review_key, text_hash
from pulse.process.language import detect_language, is_too_short, word_count
from pulse.process.normalize import has_emoji, normalize_text
from pulse.process.pipeline import process_review, process_reviews
from pulse.process.window import filter_window
from pulse.run import window

NOW = datetime(2026, 12, 27, tzinfo=UTC)
RUN_DATE = date(2026, 12, 27)
LONG = "The withdrawal to my bank account has been pending for three days"


def raw(i: int = 1, text: str = LONG, day: date = RUN_DATE, **kw) -> RawReview:
    return RawReview(
        source="play_store", source_review_id=str(i), rating=kw.pop("rating", 2), text=text,
        date=day, **kw,
    )  # fmt: skip


def test_normalize_preserves_case_and_punctuation() -> None:
    text = "  Worst\u200b  APP!!\n\nCafe\u0301\tnever   again... "
    assert normalize_text(text) == "Worst APP!! Café never again..."


def test_review_key() -> None:
    import hashlib

    assert review_key("play_store", "abc") == hashlib.sha256(b"play_store|abc").hexdigest()


def test_text_hash_ignores_case_and_punctuation() -> None:
    assert text_hash("Great app!!") == text_hash("great   APP")


def test_dedupe_keys_and_near_duplicates() -> None:
    a = process_review(raw(1), NOW)
    b = process_review(raw(2, LONG.upper() + "!!", RUN_DATE - timedelta(days=1)), NOW)
    kept, dropped = dedupe([a, a, b])
    assert dropped == 2
    assert [r.review_key for r in kept] == [b.review_key]


def test_short_reviews_are_discarded() -> None:
    seven = "one two three four five six seven"
    eight = "The app is very easy to use daily"
    assert is_too_short(seven) and not is_too_short(eight)
    result = process_reviews(
        [raw(1, seven), raw(2, eight), raw(3, "🔥🔥"), raw(4, seven + " 👍")],
        window(RUN_DATE),
        ingested_at=NOW,
    )
    assert result.too_short == 3
    assert [r.text for r in result.reviews] == [eight]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Great app 👍😊", "Great app"),
        ("good👍🏽app", "good app"),
        ("I ❤️ this 🇮🇳", "I this"),
        ("⭐⭐⭐⭐⭐ number 1️⃣", "number"),
        ("Lost ₹500 on F&O!", "Lost ₹500 on F&O!"),
    ],
)
def test_emoji_removed(text: str, expected: str) -> None:
    assert normalize_text(text) == expected
    assert not has_emoji(normalize_text(text))


def test_window_boundaries() -> None:
    span = window(RUN_DATE, 12)
    reviews = [
        raw(1, day=span.start - timedelta(days=1)),
        raw(2, day=span.start),
        raw(3, day=span.end),
        raw(4, day=span.end + timedelta(days=1)),
    ]
    assert [r.source_review_id for r in filter_window(reviews, RUN_DATE, 12)] == ["2", "3"]


@pytest.mark.parametrize(
    "text",
    [
        "The app keeps crashing during market hours",
        "Add volume profile visible range indicator",
        "it's very good aap and your income is groww",
        "all tha best.but extra charges very bad.",
        "I do not know what to do with this app anymore",
    ],
)
def test_english_kept(text: str) -> None:
    assert detect_language(text) == "en"


@pytest.mark.parametrize(
    "text",
    [
        "यह ऐप बहुत खराब है और पैसे वापस नहीं आते हैं",
        "இந்த செயலி மிகவும் மோசமாக உள்ளது பணம் திரும்ப வரவில்லை என்பது மிகவும் வருத்தம்",
        "Cette application est vraiment très mauvaise et je ne la recommande à personne",
        "bhai mera paisa kab aayega withdrawal nahi ho raha",
        "app bahut accha hai lekin charges zyada hain",
        "ye app kaam nahi kar raha hai aaj subah se",
        "ami ajke theke proti din akbar kore chart dekte asbo",
    ],
)
def test_non_english_discarded(text: str) -> None:
    result = process_reviews([raw(1, text)], window(RUN_DATE), ingested_at=NOW)
    assert result.other_language == 1 and not result.reviews


def test_word_count_ignores_emoji() -> None:
    assert word_count(normalize_text("🔥🔥")) == 0


def test_pii_flag_from_text_title_or_adapter() -> None:
    assert process_review(raw(1, LONG + " call 9876543210"), NOW).pii_flag
    assert process_review(raw(1, title="mail x@example.com"), NOW).pii_flag
    assert process_review(raw(1, pii_flag=True), NOW).pii_flag
    assert not process_review(raw(1), NOW).pii_flag
