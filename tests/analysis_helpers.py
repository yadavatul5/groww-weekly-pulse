from __future__ import annotations

import zlib
from collections.abc import Sequence
from datetime import UTC, date, datetime

import numpy as np

from pulse.analysis.embed import normalize_rows
from pulse.analysis.keywords import tokenize
from pulse.config import ThemeDefinition
from pulse.models import Review


class FakeEmbedder:
    """Deterministic bag-of-words vectors, so tests need no model download."""

    model = "fake-embedder"

    def __init__(self) -> None:
        self.calls = 0
        self.encoded: list[str] = []

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        self.calls += 1
        self.encoded.extend(texts)
        matrix = np.zeros((len(texts), 256), dtype=np.float32)
        for row, text in enumerate(texts):
            for token in tokenize(text):
                matrix[row, zlib.crc32(token.encode()) % 256] += 1.0
        return normalize_rows(matrix)


class NullEmbedder:
    """Returns zero vectors, which disables semantic scores."""

    model = "null-embedder"

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        return np.zeros((len(texts), 4), dtype=np.float32)


def review(
    key: str,
    text: str,
    rating: int = 1,
    day: date = date(2026, 12, 20),
    pii: bool = False,
) -> Review:
    return Review(
        review_key=key,
        source="play_store",
        rating=rating,
        text=text,
        review_date=day,
        language="en",
        word_count=len(text.split()),
        pii_flag=pii,
        ingested_at=datetime(2026, 12, 27, tzinfo=UTC),
    )


def theme(theme_id: str, keyword: str, priority: float = 1.0) -> ThemeDefinition:
    return ThemeDefinition(
        theme_id=theme_id,
        label=theme_id.title(),
        description=f"{theme_id} issues",
        priority=priority,
        keywords={keyword: 1.0},
        examples=[f"{keyword} example number {i}" for i in range(5)],
    )
