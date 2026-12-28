"""Clause splitting, complaint detection, and keyword scoring."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

_TOKEN = re.compile(r"[a-z0-9]+(?:[&'][a-z0-9]+)*")
_AMPERSAND = re.compile(r"(?<=[a-z])\s*&\s*(?=[a-z]\b)")
# Sentence ends, keeping decimals such as 1.5 intact.
_SENTENCE = re.compile(r"(?<!\d)\.+|\.+(?!\d)|[!?;]+|\n+")
_CONTRAST = re.compile(
    r"\b(?:but|however|although|though|whereas|except|only issue|only problem|"
    r"only drawback|one issue|one problem|only thing)\b",
    re.IGNORECASE,
)
_ABBREVIATIONS = re.compile(r"\b(rs|mr|mrs|dr|vs|e\.g|i\.e|a\.m|p\.m)\.", re.IGNORECASE)
_US = re.compile(r"\bu\.\s?s\b\.?", re.IGNORECASE)


def tokenize(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("‘", "'")
    text = _AMPERSAND.sub("&", text)
    return _TOKEN.findall(text)


@dataclass(frozen=True)
class Clause:
    text: str
    tokens: tuple[str, ...]
    complaint: bool


class PhraseMatcher:
    """Whole-word and phrase matching over token lists."""

    def __init__(self, phrases: Mapping[str, float]) -> None:
        self._index: dict[str, list[tuple[tuple[str, ...], float]]] = {}
        merged: dict[tuple[str, ...], float] = {}
        for phrase, weight in phrases.items():
            key = tuple(tokenize(phrase))
            if key:
                merged[key] = max(weight, merged.get(key, 0.0))
        for key, weight in merged.items():
            self._index.setdefault(key[0], []).append((key, weight))
        for entries in self._index.values():
            entries.sort(key=lambda e: (-len(e[0]), e[0]))

    def matches(self, tokens: Iterable[str]) -> dict[tuple[str, ...], float]:
        """Return distinct matches, preferring the longest phrase at each position."""
        tokens = tuple(tokens)
        found: dict[tuple[str, ...], float] = {}
        i = 0
        while i < len(tokens):
            for key, weight in self._index.get(tokens[i], ()):
                if tokens[i : i + len(key)] == key:
                    found[key] = weight
                    i += len(key)
                    break
            else:
                i += 1
        return found

    def score(self, tokens: Iterable[str]) -> float:
        return min(1.0, sum(self.matches(tokens).values()))

    def any(self, tokens: Iterable[str]) -> bool:
        return bool(self.matches(tokens))


def _cues(*phrases: str) -> PhraseMatcher:
    return PhraseMatcher(dict.fromkeys(phrases, 1.0))


_COMPLAINT = _cues(
    "not working",
    "not work",
    "doesn't work",
    "does not work",
    "didn't work",
    "won't work",
    "not showing",
    "not shown",
    "not available",
    "not able",
    "unable",
    "can't",
    "cannot",
    "cant",
    "couldn't",
    "could not",
    "couldnt",
    "doesn't",
    "does not",
    "didn't",
    "did not",
    "isn't",
    "is not",
    "aren't",
    "are not",
    "wasn't",
    "was not",
    "will not",
    "won't open",
    "won't let",
    "won't allow",
    "won't load",
    "haven't",
    "hasn't",
    "have not",
    "has not",
    "never",
    "no option",
    "no response",
    "no reply",
    "no support",
    "not getting",
    "not received",
    "not receiving",
    "not good",
    "not happy",
    "not satisfied",
    "not clear",
    "not proper",
    "not responding",
    "not opening",
    "not loading",
    "not executed",
    "not credited",
    "not updated",
    "not reflecting",
    "issue",
    "issues",
    "problem",
    "problems",
    "bug",
    "bugs",
    "glitch",
    "glitches",
    "error",
    "errors",
    "lag",
    "lags",
    "laggy",
    "lagging",
    "hang",
    "hangs",
    "hanging",
    "hanged",
    "freeze",
    "freezes",
    "freezing",
    "crash",
    "crashes",
    "crashed",
    "crashing",
    "stuck",
    "slow",
    "delay",
    "delayed",
    "delays",
    "fail",
    "failed",
    "fails",
    "failure",
    "too high",
    "very high",
    "high",
    "higher",
    "too much",
    "too many",
    "too slow",
    "too long",
    "too small",
    "expensive",
    "costly",
    "excessive",
    "bad",
    "worst",
    "worse",
    "poor",
    "pathetic",
    "terrible",
    "horrible",
    "awful",
    "useless",
    "disappointing",
    "disappointed",
    "disappointment",
    "frustrating",
    "frustrated",
    "annoying",
    "irritating",
    "confusing",
    "confusion",
    "complicated",
    "difficult",
    "drawback",
    "downside",
    "missing",
    "removed",
    "lack",
    "lacks",
    "lacking",
    "wrong",
    "incorrect",
    "inaccurate",
    "misleading",
    "hidden",
    "fraud",
    "scam",
    "complaint",
    "concern",
    "concerned",
    "fix",
    "resolve",
    "repair",
    "why",
    "improve",
    "improvement",
    "improvements needed",
    "reduce",
    "lower the",
    "pending",
    "unresolved",
    "rude",
    "unresponsive",
    "still",
    "unfortunately",
    "sadly",
    "disappeared",
    "gone",
    "broken",
    "loss",
    "losses",
)
_REQUEST = _cues(
    "please",
    "pls",
    "plz",
    "kindly",
    "request",
    "suggest",
    "suggestion",
    "suggestions",
    "should",
    "need",
    "needs",
    "want",
    "wish",
    "would like",
    "would also like",
    "would be",
    "unhappy",
    "not happy",
    "dissatisfied",
    "unsatisfied",
    "not satisfied",
    "could you",
    "can you",
    "hope",
    "expect",
    "expected",
    "add",
    "provide",
    "introduce",
    "include",
    "enable",
    "bring",
    "consider",
    "feedback",
    "allow",
    "make it",
    "must",
    "at least",
    "atleast",
    "instead",
    "better if",
    "if possible",
    "recommended to",
)
_PRAISE = _cues(
    "good",
    "great",
    "excellent",
    "amazing",
    "awesome",
    "best",
    "nice",
    "love",
    "loved",
    "fantastic",
    "wonderful",
    "superb",
    "outstanding",
    "perfect",
    "fabulous",
    "brilliant",
    "easy",
    "simple",
    "smooth",
    "user friendly",
    "friendly",
    "helpful",
    "useful",
    "reliable",
    "trustworthy",
    "satisfied",
    "happy",
    "impressed",
    "appreciate",
    "thanks",
    "thank you",
    "recommend",
    "recommended",
    "clean",
    "intuitive",
    "convenient",
    "fast",
    "quick",
    "fine",
    "ok",
    "okay",
    "like",
    "liked",
    "enjoy",
    "enjoying",
    "kudos",
)
_NEGATION = frozenset({"not", "no", "never", "isn't", "wasn't", "don't", "doesn't", "didn't"})
# Phrases that contain a complaint cue but express praise.
_NEGATED_COMPLAINT = re.compile(
    r"\b(?:no|without|never|zero|free of|free from)\s+(?:any\s+|a\s+)?"
    r"(?:issues?|problems?|lags?|lagging|glitch(?:es)?|bugs?|errors?|delays?|complaints?|"
    r"hidden charges?|hanging|crashes?|crash)\b|\b(?:hassle|lag|bug|glitch)[\s-]free\b|"
    r"\bnever\s+(?:had|faced|face|have|experienced)\s+(?:any\s+)?(?:issues?|problems?)\b",
    re.IGNORECASE,
)


def _has_praise(tokens: tuple[str, ...]) -> bool:
    for i in range(len(tokens)):
        if any(key[0] == tokens[i] for key in _PRAISE.matches(tokens[i : i + 2])):
            if any(t in _NEGATION for t in tokens[max(0, i - 2) : i]):
                continue
            return True
    return False


def _has_negated_praise(tokens: tuple[str, ...]) -> bool:
    for i, token in enumerate(tokens):
        if token in _NEGATION and _PRAISE.any(tokens[i + 1 : i + 3]):
            return True
    return False


def split_text(text: str) -> list[tuple[str, bool]]:
    """Split a review into clauses, flagging those that follow a contrast word."""
    text = _US.sub("US", text)
    text = _ABBREVIATIONS.sub(lambda m: m.group(1).replace(".", "") + " ", text)
    parts: list[tuple[str, bool]] = []
    for sentence in _SENTENCE.split(text):
        sentence = sentence.strip(" ,:-–—")
        if not sentence:
            continue
        cuts = [m.start() for m in _CONTRAST.finditer(sentence)]
        bounds = [0, *[c for c in cuts if c > 0], len(sentence)]
        for start, end in zip(bounds, bounds[1:], strict=False):
            piece = sentence[start:end].strip(" ,:-–—")
            if piece:
                parts.append((piece, bool(_CONTRAST.match(piece))))
    return parts


def split_clauses(text: str, rating: int | None = None) -> list[Clause]:
    """Split a review and mark complaint or request clauses."""
    negative = rating is not None and rating <= 3
    clauses: list[Clause] = []
    for piece, contrast in split_text(text):
        tokens = tuple(tokenize(piece))
        if not tokens:
            continue
        cue_tokens = tuple(tokenize(_NEGATED_COMPLAINT.sub(" ", piece)))
        complaint = (
            _COMPLAINT.any(cue_tokens) or _REQUEST.any(cue_tokens) or _has_negated_praise(tokens)
        )
        praise = _has_praise(tokens)
        if contrast and not (praise and not complaint):
            complaint = True
        if negative and not (praise and not complaint):
            complaint = True
        clauses.append(Clause(piece, tokens, complaint))
    return clauses
