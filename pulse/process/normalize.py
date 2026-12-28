"""Text normalization that preserves casing and punctuation."""

from __future__ import annotations

import re
import unicodedata

# Zero-width space, non-joiner, joiner, word joiner, BOM, and bidi marks.
ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff\u200e\u200f"
_ZERO_WIDTH_TABLE = str.maketrans("", "", ZERO_WIDTH)
_WHITESPACE = re.compile(r"\s+")

_EMOJI_CHARS = (
    "\U0001f000-\U0001faff"  # pictographs, emoticons, flags, skin tones
    "\u2300-\u23ff"  # technical symbols (⌚ ⏰)
    "\u25a0-\u25ff"  # geometric shapes (▶ ◀)
    "\u2600-\u27bf"  # misc symbols and dingbats
    "\u2900-\u297f"  # supplemental arrows
    "\u2b00-\u2bff"  # misc symbols and arrows (⭐)
    "\u2194-\u2199\u21a9\u21aa"
    "\u203c\u2049\u2139\u24c2\u3030\u303d\u3297\u3299"
    "\ufe0e\ufe0f\u20e3"  # variation selectors and keycap
    "\U000e0020-\U000e007f"  # tag characters
)
_EMOJI = re.compile(rf"(?:[0-9#*]\ufe0f?\u20e3|[\u00a9\u00ae\u2122]\ufe0f|[{_EMOJI_CHARS}])+")


def has_emoji(text: str) -> bool:
    return _EMOJI.search(text) is not None


def remove_emoji(text: str) -> str:
    """Replace emoji with spaces so neighbouring words stay separate."""
    return _EMOJI.sub(" ", text)


def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    text = text.translate(_ZERO_WIDTH_TABLE)
    text = remove_emoji(text)
    text = unicodedata.normalize("NFC", text)
    return _WHITESPACE.sub(" ", text).strip()
