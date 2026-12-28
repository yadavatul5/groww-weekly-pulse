"""Turn raw reviews into storable `Review` records."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pulse.models import RawReview, Review
from pulse.process.dedupe import dedupe, review_key
from pulse.process.language import detect_language, is_too_short, keep_language, word_count
from pulse.process.normalize import normalize_text
from pulse.process.pii import detect_pii
from pulse.process.window import in_window
from pulse.run import Window


@dataclass
class ProcessResult:
    reviews: list[Review] = field(default_factory=list)
    in_window: int = 0
    invalid: int = 0
    too_short: int = 0
    other_language: int = 0
    duplicates: int = 0
    discarded: set[str] = field(default_factory=set)


def process_review(raw: RawReview, ingested_at: datetime) -> Review | None:
    text = normalize_text(raw.text)
    if not text or raw.rating is None:
        return None
    title = normalize_text(raw.title) or None
    pii = raw.pii_flag or detect_pii(text).pii_flag or bool(title and detect_pii(title).pii_flag)
    return Review(
        review_key=review_key(raw.source, raw.source_review_id),
        source=raw.source,
        rating=raw.rating,
        title=title,
        text=text,
        review_date=raw.date,
        app_version=normalize_text(raw.app_version) or None,
        language=detect_language(text),
        word_count=word_count(text),
        pii_flag=pii,
        low_content=False,
        ingested_at=ingested_at,
    )


def process_reviews(
    raws: Iterable[RawReview],
    span: Window,
    languages: Sequence[str] = ("en",),
    ingested_at: datetime | None = None,
) -> ProcessResult:
    ingested_at = ingested_at or datetime.now(UTC).replace(microsecond=0)
    result = ProcessResult()
    processed: list[Review] = []
    for raw in raws:
        if not in_window(raw.date, span):
            continue
        result.in_window += 1
        text = normalize_text(raw.text)
        if raw.rating is None or not raw.text.strip():
            result.invalid += 1
            continue
        if is_too_short(text):
            result.too_short += 1
            result.discarded.add(review_key(raw.source, raw.source_review_id))
            continue
        review = process_review(raw, ingested_at)
        if review is None:
            result.invalid += 1
        elif not keep_language(review.language or "und", languages):
            result.other_language += 1
            result.discarded.add(review.review_key)
        else:
            processed.append(review)
    result.reviews, result.duplicates = dedupe(processed)
    return result
