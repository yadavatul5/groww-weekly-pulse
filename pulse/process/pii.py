"""Regex-based PII detection for review text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

PIIKind = Literal["email", "phone", "pan", "aadhaar", "upi", "url", "number"]


@dataclass(frozen=True)
class PIISpan:
    kind: PIIKind
    start: int
    end: int


@dataclass(frozen=True)
class PIIResult:
    pii_flag: bool
    spans: tuple[PIISpan, ...]


_TLDS = "com|in|org|net|co|io|me|ly|app|info|xyz|online|site|link|gov|edu|biz|ai|dev|live|shop"

_URL = re.compile(
    r"(?i)(?:\b(?:https?|ftp)://[^\s<>\"']+"
    r"|\bwww\.[^\s<>\"']+"
    rf"|(?<![\w@.\-])(?:[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?\.)+(?:{_TLDS})\b(?:/[^\s<>\"']*)?)"
)
_EMAIL = re.compile(r"(?i)(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b")
_UPI = re.compile(r"(?i)(?<![\w.\-@])[\w.\-]+@[a-z]{2,}\b(?!\.[a-z]|@)")
_PAN = re.compile(r"(?i)(?<![a-z0-9])[a-z]{5}\d{4}[a-z](?![a-z0-9])")
_AADHAAR = re.compile(r"(?<![\d])\d{4}[ \-]?\d{4}[ \-]?\d{4}(?![\d])")
_PHONE = re.compile(r"(?<![\w+])(?:(?:\+|00)?91[\s.\-]?|0)?[6-9](?:[\s.\-]?\d){9}(?![\d])")
_LONG_NUMBER = re.compile(r"(?<!\d)\d{8,}(?!\d)")
# Grouped account-like numbers such as 1234-5678-90 or 1234 5678 9012 3456.
_GROUPED_NUMBER = re.compile(r"(?<![\d\-])\d{3,6}(?:[\- ]\d{3,6}){1,4}(?![\d])")

_CURRENCY_BEFORE = re.compile(r"(?i)(?:₹|\$|\brs\.?|\binr|\brupees?|\busd)\s*$")
_CURRENCY_AFTER = re.compile(r"(?i)^\s*(?:/-|rs\b|inr\b|rupees?\b|rupaye\b|₹)")
_QUANTITY_AFTER = re.compile(
    r"(?i)^\s*(?:shares?|qty|quantity|units?|lots?|stocks?|users?|people|customers?|downloads?)\b"
)
_DATE_LIKE = re.compile(r"^(?:\d{4}[\- ]\d{2}[\- ]\d{2}|\d{2}[\- ]\d{2}[\- ]\d{4})$")
_DATE_BEFORE = re.compile(r"(?i)\b(?:date|dated|dt|on)\W*$")
_COMPACT_DATE = re.compile(
    r"^(?:(?:0[1-9]|[12]\d|3[01])(?:0[1-9]|1[0-2])20\d{2}"
    r"|20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))$"
)
_YEAR_RANGE = re.compile(r"^(?:19|20)\d{2}[\- ](?:19|20)\d{2}$")
_TRAILING_PUNCT = ".,;:!?)]}'\""


def _is_amount(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 10) : start]
    after = text[end : end + 12]
    if _CURRENCY_BEFORE.search(before) or _CURRENCY_AFTER.match(after):
        return True
    if _QUANTITY_AFTER.match(after):
        return True
    # Part of a decimal or comma-grouped amount.
    if start >= 2 and text[start - 1] in ".," and text[start - 2].isdigit():
        return True
    return end + 1 < len(text) and text[end] in ".," and text[end + 1].isdigit()


def _phone_ok(match: re.Match[str]) -> bool:
    raw = match.group(0)
    separators = re.findall(r"[\s.\-]", raw)
    if not separators:
        return True
    groups = re.findall(r"\d+", raw)
    if groups[0] in {"91", "091", "0091", "0"} and len(groups) > 1:
        groups = groups[1:]
    if len(groups) == 1:
        return True
    # Accept common groupings only: 5-5, 3-3-4, 4-3-3, 3-4-3, 4-6, 2-4-4.
    shape = tuple(len(g) for g in groups)
    return shape in {(5, 5), (3, 3, 4), (4, 3, 3), (3, 4, 3), (4, 6), (6, 4), (2, 4, 4), (3, 7)}


def _url_ok(raw: str) -> bool:
    lowered = raw.lower()
    if lowered.startswith(("http://", "https://", "ftp://", "www.")):
        return True
    host = raw.split("/", 1)[0]
    label, _, tld = host.rpartition(".")
    # "app.In" style typos from a missing space after a full stop.
    if tld != tld.lower() and raw != raw.upper():
        return False
    tld = tld.lower()
    if tld in {"me", "live", "app", "link", "shop", "dev", "site"}:
        # These TLDs are also words, so require a path.
        return "/" in raw
    if tld in {"in", "co", "ai"}:
        return len(label) >= 3
    return True


def detect_pii(text: str) -> PIIResult:
    """Find PII spans in `text`. Overlapping matches keep the most specific detector."""
    spans: list[PIISpan] = []

    def add(kind: PIIKind, start: int, end: int) -> None:
        if end <= start or any(start < s.end and s.start < end for s in spans):
            return
        spans.append(PIISpan(kind, start, end))

    for m in _URL.finditer(text):
        raw = m.group(0).rstrip(_TRAILING_PUNCT)
        if _url_ok(raw):
            add("url", m.start(), m.start() + len(raw))
    for m in _EMAIL.finditer(text):
        add("email", m.start(), m.end())
    for m in _UPI.finditer(text):
        add("upi", m.start(), m.end())
    for m in _PAN.finditer(text):
        raw = m.group(0)
        # Lowercase matches must use a valid PAN holder-type character.
        if raw.isupper() or raw[3].upper() in "ABCFGHLJPT":
            add("pan", m.start(), m.end())
    for m in _AADHAAR.finditer(text):
        if not _is_amount(text, m.start(), m.end()):
            add("aadhaar", m.start(), m.end())
    for m in _PHONE.finditer(text):
        if _phone_ok(m) and not _is_amount(text, m.start(), m.end()):
            add("phone", m.start(), m.end())
    for m in _LONG_NUMBER.finditer(text):
        before = text[max(0, m.start() - 12) : m.start()]
        if _DATE_BEFORE.search(before) and _COMPACT_DATE.match(m.group(0)):
            continue
        if not _is_amount(text, m.start(), m.end()):
            add("number", m.start(), m.end())
    for m in _GROUPED_NUMBER.finditer(text):
        raw = m.group(0)
        digits = sum(c.isdigit() for c in raw)
        groups = re.split(r"[\- ]", raw)
        if digits < 8 or _DATE_LIKE.match(raw) or _YEAR_RANGE.match(raw):
            continue
        if _is_amount(text, m.start(), m.end()):
            continue
        # Space-separated pairs are often two unrelated figures ("500 1000").
        if (
            " " in raw
            and "-" not in raw
            and not (len(groups) >= 3 and len(set(map(len, groups))) == 1)
        ):
            continue
        if len(groups) == 2 and all(g.endswith("00") for g in groups):
            continue
        add("number", m.start(), m.end())

    spans.sort(key=lambda s: s.start)
    return PIIResult(pii_flag=bool(spans), spans=tuple(spans))


def mask_pii(text: str, replacement: str = "[redacted]") -> str:
    """Return a copy of `text` with detected PII spans replaced."""
    parts: list[str] = []
    cursor = 0
    for span in detect_pii(text).spans:
        parts.append(text[cursor : span.start])
        parts.append(replacement)
        cursor = span.end
    parts.append(text[cursor:])
    return "".join(parts)


@dataclass(frozen=True)
class MaskedText:
    """A masked copy of review text that can map offsets back to the original."""

    original: str
    text: str
    spans: tuple[PIISpan, ...]
    replacement: str = "[redacted]"

    def to_original(self, offset: int) -> int:
        shift = 0
        for span in self.spans:
            start = span.start + shift
            end = start + len(self.replacement)
            if offset <= start:
                break
            if offset < end:
                return span.start
            shift += len(self.replacement) - (span.end - span.start)
        return max(0, min(len(self.original), offset - shift))


def masked(text: str, replacement: str = "[redacted]") -> MaskedText:
    spans = detect_pii(text).spans
    return MaskedText(text, mask_pii(text, replacement), spans, replacement)
