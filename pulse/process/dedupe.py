"""Review identity keys and duplicate detection."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from pulse.models import Review
from pulse.process.normalize import normalize_text

_NON_WORD = re.compile(r"[\W_]+")


def review_key(source: str, source_review_id: str) -> str:
    return hashlib.sha256(f"{source}|{source_review_id}".encode()).hexdigest()


# Short generic reviews ("good", "best app for trading") are written independently by
# many users, so only longer texts are treated as near-duplicates.
MIN_NEAR_DUPLICATE_WORDS = 8


def text_hash(text: str) -> str:
    """Hash of the case-folded text with punctuation removed, for near-duplicate detection."""
    normalized = normalize_text(text).casefold()
    canonical = _NON_WORD.sub(" ", normalized).strip() or normalized
    return hashlib.sha256(canonical.encode()).hexdigest()


def near_duplicate_key(text: str) -> str | None:
    """Return the text hash for reviews long enough to be near-duplicate candidates."""
    canonical = _NON_WORD.sub(" ", normalize_text(text).casefold()).strip()
    if len(canonical.split()) < MIN_NEAR_DUPLICATE_WORDS:
        return None
    return hashlib.sha256(canonical.encode()).hexdigest()


def dedupe(reviews: Iterable[Review]) -> tuple[list[Review], int]:
    """Drop repeated keys and near-duplicate texts.

    The earliest review of each text is kept, with ties broken by key, so the choice is
    stable across runs. Returns the kept reviews and the number dropped.
    """
    by_key: dict[str, Review] = {}
    dropped = 0
    for review in reviews:
        if review.review_key in by_key:
            dropped += 1
            continue
        by_key[review.review_key] = review

    kept: dict[str, Review] = {}
    for review in sorted(by_key.values(), key=lambda r: (r.review_date, r.review_key)):
        digest = near_duplicate_key(review.text) or f"key:{review.review_key}"
        if digest in kept:
            dropped += 1
            continue
        kept[digest] = review
    return list(kept.values()), dropped
