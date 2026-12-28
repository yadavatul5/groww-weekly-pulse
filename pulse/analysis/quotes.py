"""Verbatim quote selection for the top themes."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict

from pulse.analysis.keywords import Clause, PhraseMatcher, split_clauses, tokenize
from pulse.analysis.topics import Topic, focus_topic
from pulse.config import Taxonomy
from pulse.llm.client import LLMClient
from pulse.models import Quote, Review, Theme
from pulse.process.pii import MaskedText, detect_pii, masked
from pulse.prompts import render_prompt

ELLIPSIS = "…"
MIN_WORDS, MAX_WORDS = 8, 60
CANDIDATES_PER_THEME = 10
QUOTE_MAX_WORDS = 24
QUOTE_MIN_WORDS = 6
MIN_FOCUSED = 4  # enough on-topic candidates to leave the others out

_SENTENCE_END = re.compile(r"(?:(?<!\d)\.+|\.+(?!\d)|[!?]+|;)\s+|\n+")
_ABBREVIATION = re.compile(r"(?i)\b(?:rs|mr|mrs|dr|vs|no|e\.g|i\.e|a\.m|p\.m)\.\s+$")
_CONTRAST = re.compile(r"(?i)(?<=[\s,])(?=(?:but|however|although|though)\b)")
_WORD = re.compile(r"\S+")
_PROFANITY = re.compile(
    r"(?i)\b(?:fuck\w*|shit\w*|bitch\w*|bastard\w*|asshole\w*|bullshit|crap|dick|wtf|bc|mc|"
    r"idiot\w*|stupid|bloody|damn)\b"
)
_RANT = re.compile(r"(?i)\b(?:fraud\w*|scam\w*|cheat\w*|thie\w*|chor\w*|loot\w*|fake app)\b")
_SOURCE_LABELS = {"play_store": "Play Store", "app_store": "App Store", "file_import": "Play Store"}


class QuoteError(RuntimeError):
    pass


class QuotePick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    start: int
    end: int


class QuotePicks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    picks: list[QuotePick]


@dataclass
class ThemedReview:
    review: Review
    confidence: float
    clauses: list[Clause] = field(default_factory=list)
    keywords: frozenset[tuple[str, ...]] = frozenset()
    specificity: float = 0.0
    complaint: bool = False

    @property
    def mixed(self) -> bool:
        rating = self.review.rating or 0
        return rating == 3 or (rating >= 4 and self.complaint)


def describe_reviews(
    theme_id: str, members: Sequence[tuple[Review, float]], taxonomy: Taxonomy
) -> list[ThemedReview]:
    """Attach keyword evidence and complaint flags for one theme."""
    try:
        matcher = PhraseMatcher(taxonomy.get(theme_id).keywords)
    except KeyError:
        matcher = PhraseMatcher({})
    described = []
    for review, confidence in members:
        clauses = split_clauses(review.text, review.rating)
        found: dict[tuple[str, ...], float] = {}
        complaint_hits = 0.0
        for clause in clauses:
            hits = matcher.matches(clause.tokens)
            found.update(hits)
            if clause.complaint:
                complaint_hits = max(complaint_hits, sum(hits.values()))
        any_complaint = any(c.complaint for c in clauses)
        rating = review.rating or 3
        if rating <= 3:
            complaint = any_complaint or rating <= 2
        else:
            complaint = complaint_hits > 0 or (any_complaint and not found)
        described.append(
            ThemedReview(
                review,
                confidence,
                clauses,
                frozenset(found),
                min(1.0, sum(found.values()) / 1.5),
                complaint,
            )
        )
    return described


_GENERIC_KEYWORDS = {
    "money",
    "account",
    "my account",
    "bank",
    "trading",
    "trade",
    "option",
    "options",
    "order",
    "orders",
    "issue",
    "problem",
    "feature",
    "features",
    "support",
    "app",
    "not working",
    "fund",
    "funds",
}


def recurring_keywords(
    members: Sequence[ThemedReview], matcher: PhraseMatcher | None = None
) -> Counter[tuple[str, ...]]:
    """How often each theme keyword appears in complaints, down-weighting generic ones."""
    counts: Counter[tuple[str, ...]] = Counter()
    for member in members:
        if member.complaint:
            counts.update(member.keywords)
    weighted: Counter[tuple[str, ...]] = Counter()
    for key, n in counts.items():
        weight = matcher.score(key) if matcher else 1.0
        if " ".join(key) in _GENERIC_KEYWORDS:
            weight *= 0.3
        weighted[key] = n * weight
    return weighted


def recurring_terms(
    members: Sequence[ThemedReview], matcher: PhraseMatcher | None = None, limit: int = 6
) -> list[str]:
    counts = recurring_keywords(members, matcher)
    raw = Counter(k for m in members if m.complaint for k in m.keywords)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [" ".join(k) for k, _ in ranked if raw[k] >= 2][:limit]


def word_count(text: str) -> int:
    return len(_WORD.findall(text))


@dataclass
class Candidate:
    candidate_id: str
    theme_id: str
    member: ThemedReview
    score: float
    sent: MaskedText

    @property
    def review(self) -> Review:
        return self.member.review


def score_candidate(
    member: ThemedReview,
    theme: Theme,
    window_end: date,
    recurring: Counter[tuple[str, ...]],
    recency_days: int = 14,
) -> float:
    review = member.review
    words = word_count(review.text)
    rating = review.rating or 3
    average = theme.avg_rating or 3.0
    representative = 1.0 - abs(rating - average) / 4.0
    if rating >= 4 and member.complaint:
        # A complaint inside a positive review is still on message.
        representative = max(representative, 0.6)
    length = 1.0 if 12 <= words <= 40 else 0.4
    recent = 1.0 if review.review_date > window_end - timedelta(days=recency_days) else 0.0
    top = max(recurring.values(), default=0)
    typical = max((recurring[k] for k in member.keywords), default=0) / top if top else 0.0
    score = (
        0.20 * member.confidence
        + 0.20 * member.specificity
        + 0.25 * float(member.complaint)
        + 0.10 * representative
        + 0.10 * length
        + 0.05 * recent
        + 0.10 * typical
    )
    score += 0.10 * readability(review.text)
    if _PROFANITY.search(review.text):
        score -= 0.5
    if _RANT.search(review.text):
        score -= 0.15
    return round(score, 6)


def readability(text: str) -> float:
    """Rough preference for punctuated, well-formed sentences."""
    value = 0.0
    if text[:1].isupper():
        value += 0.3
    if re.search(r"[.!?,]", text):
        value += 0.3
    longest = max(word_count(text[s:e]) for s, e in segments(text))
    if longest <= QUOTE_MAX_WORDS:
        value += 0.4
    return value


def _focused(
    scored: Sequence[tuple[float, ThemedReview]], theme: Theme, focus: Topic, limit: int
) -> list[tuple[float, ThemedReview]]:
    """Fill the list with reviews about the focus topic, in order of preference."""
    mostly_negative = (theme.neg_share or 0.0) >= 0.4

    def tier(item: tuple[float, ThemedReview]) -> int:
        member = item[1]
        rating = member.review.rating or 5
        if not focus.in_review(member):
            return 3 if rating <= 3 or member.mixed else 4
        if rating <= 2:
            return 0
        if rating == 3:
            return 1
        # A complaint under 4–5★ reads oddly in a negative theme, so it comes last.
        return 2 if mostly_negative else 1

    ordered = sorted(scored, key=lambda item: (tier(item), -item[0], item[1].review.review_key))
    on_topic = [item for item in ordered if tier(item) <= 2]
    if mostly_negative:
        low = [item for item in on_topic if tier(item) <= 1]
        if len(low) >= MIN_FOCUSED:
            return low[:limit]
    if len(on_topic) >= MIN_FOCUSED:
        return on_topic[:limit]
    return ordered[:limit]


def quote_candidates(
    theme: Theme,
    members: Sequence[ThemedReview],
    window_end: date,
    prefix: str,
    recency_days: int = 14,
    limit: int = CANDIDATES_PER_THEME,
    matcher: PhraseMatcher | None = None,
    focus: Topic | None = None,
) -> list[Candidate]:
    recurring = recurring_keywords(members, matcher)
    eligible = [
        m
        for m in members
        if not m.review.pii_flag
        and m.review.rating is not None
        and MIN_WORDS <= word_count(m.review.text) <= MAX_WORDS
    ]
    scored = sorted(
        ((score_candidate(m, theme, window_end, recurring, recency_days), m) for m in eligible),
        key=lambda item: (-item[0], item[1].review.review_key),
    )
    if focus is not None:
        chosen = _focused(scored, theme, focus, limit)
    else:
        # Reserve places for 1–2★ reviews in proportion to how negative the theme is.
        negative = [item for item in scored if (item[1].review.rating or 5) <= 2]
        quota = min(len(negative), round(limit * (theme.neg_share or 0.0)))
        chosen = negative[:quota]
        taken = {m.review.review_key for _, m in chosen}
        chosen += [item for item in scored if item[1].review.review_key not in taken][
            : limit - len(chosen)
        ]
        chosen.sort(key=lambda item: (-item[0], item[1].review.review_key))
    return [
        Candidate(f"{prefix}{i}", theme.theme_id, m, s, masked(m.review.text))
        for i, (s, m) in enumerate(chosen, start=1)
    ]


def segments(text: str) -> list[tuple[int, int]]:
    """Contiguous spans of `text` split at sentence ends and contrast words."""
    cuts = {0, len(text)}
    for m in _SENTENCE_END.finditer(text):
        if not _ABBREVIATION.search(text[max(0, m.start() - 6) : m.end()]):
            cuts.add(m.end())
    for m in _CONTRAST.finditer(text):
        cuts.add(m.start())
    bounds = sorted(cuts)
    spans = []
    for start, end in zip(bounds, bounds[1:], strict=False):
        while end > start and text[end - 1].isspace():
            end -= 1
        while start < end and text[start].isspace():
            start += 1
        if start < end:
            spans.append((start, end))
    return spans or [(0, len(text))]


def _marked(text: str) -> str:
    """Show `text` with the character offsets of each segment."""
    return " ".join(f"[{s}:{e}] {text[s:e]}" for s, e in segments(text))


def _snap_word_start(text: str, i: int) -> int:
    while 0 < i < len(text) and not text[i - 1].isspace() and not text[i].isspace():
        i -= 1
    return i


def _snap_word_end(text: str, i: int) -> int:
    while 0 < i < len(text) and not text[i].isspace() and not text[i - 1].isspace():
        i += 1
    return i


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and (text[start].isspace() or text[start] in ",;:-–—"):
        start += 1
    while end > start and (text[end - 1].isspace() or text[end - 1] in ",;:-–—"):
        end -= 1
    return start, end


def snap(text: str, start: int, end: int) -> tuple[int, int]:
    """Move a cut to nearby segment boundaries, or else to word boundaries."""
    start = max(0, min(start, len(text)))
    end = max(start, min(end, len(text)))
    spans = segments(text)
    starts = [s for s, _ in spans]
    ends = [e for _, e in spans]

    near_start = min(starts, key=lambda s: abs(s - start))
    if abs(near_start - start) <= 12 and near_start < end:
        start = near_start
    else:
        start = _snap_word_start(text, start)
    near_end = min(ends, key=lambda e: abs(e - end))
    end = near_end if abs(near_end - end) <= 12 and near_end > start else _snap_word_end(text, end)
    return _trim(text, start, end)


def best_excerpt(
    text: str,
    matcher: PhraseMatcher | None = None,
    max_words: int = QUOTE_MAX_WORDS,
    within: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """Pick the most on-topic run of segments that fits in `max_words`."""
    lo, hi = within or (0, len(text))
    spans = [(max(s, lo), min(e, hi)) for s, e in segments(text) if s < hi and e > lo]
    spans = [(s, e) for s, e in spans if s < e] or [(lo, hi)]

    def relevance(s: int, e: int) -> float:
        piece = text[s:e]
        value = sum(matcher.matches(tokenize(piece)).values()) if matcher else 0.0
        if any(c.complaint for c in split_clauses(piece)):
            value += 1.0
        return value

    weights = [relevance(s, e) for s, e in spans]
    best: tuple[float, int, int] | None = None
    for i in range(len(spans)):
        total = 0.0
        for j in range(i, len(spans)):
            s, e = spans[i][0], spans[j][1]
            words = word_count(text[s:e])
            if words > max_words:
                break
            total += weights[j]
            value = total + 0.02 * words - (1.0 if words < QUOTE_MIN_WORDS + 2 else 0.0)
            if best is None or value > best[0]:
                best = (value, s, e)
    index = max(range(len(spans)), key=lambda k: weights[k])
    s, e = spans[index]
    long_best = word_count(text[s:e]) > max_words
    usable = best is not None and word_count(text[best[1] : best[2]]) >= QUOTE_MIN_WORDS
    if usable and best is not None and not (long_best and weights[index] > best[0] + 0.5):
        return _trim(text, best[1], best[2])

    # A single long segment: keep a word window around its strongest keyword.
    if word_count(text[s:e]) < QUOTE_MIN_WORDS:
        s, e = lo, hi
    words = list(_WORD.finditer(text, s, e))
    if len(words) <= max_words:
        return _trim(text, s, e)
    anchor = 0
    if matcher:
        hits = [matcher.score(tokenize(w.group())) for w in words]
        anchor = max(range(len(words)), key=lambda k: hits[k])
    first = max(0, min(anchor - max_words // 3, len(words) - max_words))
    return _trim(text, words[first].start(), words[first + max_words - 1].end())


def format_excerpt(text: str, start: int, end: int) -> str:
    excerpt = text[start:end]
    if text[:start].strip():
        excerpt = ELLIPSIS + excerpt
    if text[end:].strip():
        excerpt = excerpt + ELLIPSIS
    return excerpt


def excerpt_body(quote: str) -> str:
    """The quoted text without the ellipses added at cut points."""
    return quote.removeprefix(ELLIPSIS).removesuffix(ELLIPSIS)


def slice_quote(
    candidate: Candidate,
    start: int | None = None,
    end: int | None = None,
    matcher: PhraseMatcher | None = None,
    max_words: int = QUOTE_MAX_WORDS,
) -> Quote:
    """Cut a quote from the stored review text using offsets into the sent copy."""
    text = candidate.review.text
    span: tuple[int, int] | None = None
    if start is not None and end is not None and 0 <= start < end <= len(candidate.sent.text):
        s, e = snap(text, candidate.sent.to_original(start), candidate.sent.to_original(end))
        words = word_count(text[s:e])
        if words > max_words:
            span = best_excerpt(text, matcher, max_words, (s, e))
        elif words >= QUOTE_MIN_WORDS:
            span = (s, e)
    if span is None:
        span = best_excerpt(text, matcher, max_words)
    return Quote(
        text=format_excerpt(text, *span),
        source=_SOURCE_LABELS[candidate.review.source],
        rating=candidate.review.rating or 1,
        review_key=candidate.review.review_key,
    )


def is_clean(candidate: Candidate, quote: Quote) -> bool:
    if candidate.review.pii_flag or detect_pii(excerpt_body(quote.text)).pii_flag:
        return False
    # A review with any PII is never quoted, even when the excerpt itself is clean.
    return not candidate.sent.spans


def shorten_quote(quote: Quote, text: str, max_words: int) -> Quote:
    body = excerpt_body(quote.text)
    start = text.find(body)
    if start < 0 or word_count(body) <= max_words:
        return quote
    s, e = best_excerpt(text, None, max_words, (start, start + len(body)))
    return quote.model_copy(update={"text": format_excerpt(text, s, e)})


@dataclass
class QuoteSelection:
    candidates: dict[str, list[Candidate]]
    matchers: dict[str, PhraseMatcher]
    quotes: dict[str, Quote] = field(default_factory=dict)
    rejected: set[str] = field(default_factory=set)
    focus: dict[str, Topic] = field(default_factory=dict)

    def fallback(self, theme_id: str) -> Quote:
        for candidate in self.candidates[theme_id]:
            key = candidate.review.review_key
            if key in self.rejected:
                continue
            quote = slice_quote(candidate, matcher=self.matchers[theme_id])
            if is_clean(candidate, quote):
                self.quotes[theme_id] = quote
                return quote
            self.rejected.add(key)
        raise QuoteError(f"no usable quote candidate left for theme {theme_id!r}")

    def replace(self, theme_id: str) -> Quote:
        current = self.quotes.get(theme_id)
        if current:
            self.rejected.add(current.review_key)
        return self.fallback(theme_id)


def theme_matcher(taxonomy: Taxonomy, theme_id: str) -> PhraseMatcher:
    try:
        return PhraseMatcher(taxonomy.get(theme_id).keywords)
    except KeyError:
        return PhraseMatcher({})


def select_quotes(
    llm: LLMClient,
    themes: Sequence[Theme],
    members: dict[str, list[ThemedReview]],
    taxonomy: Taxonomy,
    window_end: date,
    recency_days: int = 14,
    exclude: Collection[str] = (),
) -> QuoteSelection:
    selection = QuoteSelection({}, {}, rejected=set(exclude))
    groups = []
    for index, theme in enumerate(themes, start=1):
        pool = [m for m in members[theme.theme_id] if m.review.review_key not in exclude]
        matcher = theme_matcher(taxonomy, theme.theme_id)
        focus = focus_topic(theme.theme_id, members[theme.theme_id])
        candidates = quote_candidates(
            theme, pool, window_end, f"t{index}c", recency_days, matcher=matcher, focus=focus
        )
        if not candidates:
            raise QuoteError(f"no quote candidates for theme {theme.label!r}")
        selection.candidates[theme.theme_id] = candidates
        selection.matchers[theme.theme_id] = focus.matcher if focus else matcher
        if focus:
            selection.focus[theme.theme_id] = focus
        groups.append(
            {
                "label": theme.label,
                "description": theme.description,
                "focus": focus.label if focus else None,
                "terms": recurring_terms(members[theme.theme_id], matcher),
                "candidates": [
                    {
                        "id": c.candidate_id,
                        "rating": c.review.rating,
                        "text": _marked(c.sent.text),
                    }
                    for c in candidates
                ],
            }
        )

    prompt = render_prompt("pick_quotes", themes=groups, max_words=QUOTE_MAX_WORDS)
    picks = llm.complete_json(prompt, QuotePicks).picks
    by_id = {c.candidate_id: c for cs in selection.candidates.values() for c in cs}
    chosen: dict[str, QuotePick] = {}
    for pick in picks:
        candidate = by_id.get(pick.candidate_id.strip())
        if candidate and candidate.theme_id not in chosen:
            chosen[candidate.theme_id] = pick

    for theme in themes:
        pick = chosen.get(theme.theme_id)
        if pick:
            candidate = by_id[pick.candidate_id.strip()]
            quote = slice_quote(candidate, pick.start, pick.end, selection.matchers[theme.theme_id])
            focus = selection.focus.get(theme.theme_id)
            if focus and focus.in_review(candidate.member) and not focus.covers(quote.text):
                quote = slice_quote(candidate, matcher=focus.matcher)
            if is_clean(candidate, quote):
                selection.quotes[theme.theme_id] = quote
                continue
            selection.rejected.add(candidate.review.review_key)
        selection.fallback(theme.theme_id)
    return selection
