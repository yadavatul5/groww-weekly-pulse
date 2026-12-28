"""Common interface for review sources."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Protocol

from pulse.models import RawReview
from pulse.process.normalize import normalize_text

SourceStatus = Literal["ok", "partial", "failed"]


@dataclass
class SourceResult:
    reviews: list[RawReview] = field(default_factory=list)
    status: SourceStatus = "ok"
    error: str | None = None
    earliest_date: date | None = None
    skipped: int = 0

    def __post_init__(self) -> None:
        if self.earliest_date is None and self.reviews:
            self.earliest_date = min(r.date for r in self.reviews)


class ReviewSource(Protocol):
    name: str

    def fetch(self, since: date, until: date) -> SourceResult: ...


_GENERIC_NAMES = {"a google user", "google user", "anonymous", "user", "unknown"}
_NAME_STOPWORDS = {
    "about", "account", "after", "again", "also", "always", "amount", "android", "app",
    "apps", "back", "bank", "best", "better", "bro", "buy", "call", "care", "cash",
    "customer", "dear", "does", "done", "down", "even", "ever", "every", "fast", "from",
    "fund", "funds", "good", "google", "great", "grow", "groww", "happy", "have", "help",
    "here", "india", "indian", "invest", "investor", "just", "king", "like", "love",
    "lucky", "make", "market", "money", "more", "much", "nice", "only", "option", "order",
    "please", "price", "queen", "real", "sell", "service", "share", "shares", "sir",
    "slow", "smart", "stock", "stocks", "super", "support", "team", "thank", "thanks",
    "that", "the", "this", "time", "trade", "trader", "trading", "update", "user",
    "very", "well", "will", "with", "worst", "your", "and", "for", "not", "you", "are",
    "can", "but", "all", "any", "one", "two", "new", "old", "now", "out", "off", "get",
    "got", "use", "pay", "day", "days", "jan", "feb", "mar", "apr", "may", "jun", "jul",
    "aug", "sep", "oct", "nov", "dec", "tata", "nifty", "sensex", "che", "hai", "nahi",
    "bhai", "madam", "mr", "mrs", "official", "online", "world", "life", "star",
}  # fmt: skip


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", normalize_text(text).casefold())


def mentions_name(name: str | None, *texts: str | None) -> bool:
    """Return True if the reviewer's display name, or a distinctive part of it, is in `texts`.

    The name is used only for this comparison and is not retained.
    """
    if not name:
        return False
    name_words = _words(name)
    if not name_words or " ".join(name_words) in _GENERIC_NAMES:
        return False
    body = [w for t in texts if t for w in _words(t)]
    if not body:
        return False

    size = len(name_words)
    if size > 1:
        for i in range(len(body) - size + 1):
            if body[i : i + size] == name_words:
                return True

    distinctive = {w for w in name_words if len(w) >= 3 and w not in _NAME_STOPWORDS}
    return any(w in distinctive for w in body)
