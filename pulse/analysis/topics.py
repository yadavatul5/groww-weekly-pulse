"""Find the most common concrete issue inside a theme."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from pulse.analysis.keywords import PhraseMatcher, tokenize

if TYPE_CHECKING:
    from pulse.analysis.quotes import ThemedReview

MIN_MENTIONS = 2
_WEIGHT = 3.0  # outweighs the complaint bonus when an excerpt is cut


@dataclass(frozen=True)
class Topic:
    label: str
    matcher: PhraseMatcher
    mentions: int

    def covers(self, text: str) -> bool:
        return self.matcher.any(tokenize(text))

    def in_review(self, member: ThemedReview) -> bool:
        return any(c.complaint and self.matcher.any(c.tokens) for c in member.clauses)


@cache
def _groups(theme_id: str) -> tuple[tuple[str, PhraseMatcher], ...]:
    data = yaml.safe_load(Path(__file__).with_suffix(".yaml").read_text(encoding="utf-8"))
    return tuple(
        (label, PhraseMatcher(dict.fromkeys(map(str, phrases), _WEIGHT)))
        for label, phrases in (data.get(theme_id) or {}).items()
    )


def _stem(token: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _fallback_groups(members: Sequence[ThemedReview]) -> list[tuple[str, PhraseMatcher]]:
    """Group a theme's own keywords by stem when it has no topic list."""
    from pulse.analysis.quotes import _GENERIC_KEYWORDS

    counts = Counter(k for m in members if m.complaint for k in m.keywords)
    stems: dict[tuple[str, ...], list[str]] = {}
    for key, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        phrase = " ".join(key)
        if phrase not in _GENERIC_KEYWORDS:
            stems.setdefault(tuple(_stem(t) for t in key), []).append(phrase)
    return [(p[0], PhraseMatcher(dict.fromkeys(p, _WEIGHT))) for p in stems.values()]


def topics_for(theme_id: str, members: Sequence[ThemedReview]) -> list[Topic]:
    """Topics ranked by how many complaints raise them, most common first."""
    groups = _groups(theme_id) or _fallback_groups(members)
    complaints = [m for m in members if m.complaint]
    ranked = []
    for label, matcher in groups:
        probe = Topic(label, matcher, 0)
        hits = [m for m in complaints if probe.in_review(m)]
        if len(hits) < MIN_MENTIONS:
            continue
        # Low ratings carry a little more weight than requests in positive reviews.
        weight = sum(1.0 if (m.review.rating or 3) <= 2 else 0.7 for m in hits)
        ranked.append((-weight, label, Topic(label, matcher, len(hits))))
    return [topic for *_, topic in sorted(ranked, key=lambda r: r[:2])]


def focus_topic(theme_id: str, members: Sequence[ThemedReview]) -> Topic | None:
    topics = topics_for(theme_id, members)
    return topics[0] if topics else None
