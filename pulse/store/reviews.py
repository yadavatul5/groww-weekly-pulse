"""Read and write reviews in SQLite."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from pulse.models import Review
from pulse.process.dedupe import near_duplicate_key

_COLUMNS = (
    "review_key",
    "source",
    "rating",
    "title",
    "text",
    "review_date",
    "app_version",
    "language",
    "word_count",
    "pii_flag",
    "low_content",
    "ingested_at",
)
_MUTABLE = tuple(c for c in _COLUMNS if c not in {"review_key", "ingested_at"})

_UPSERT = f"""
INSERT INTO reviews ({", ".join(_COLUMNS)})
VALUES ({", ".join("?" for _ in _COLUMNS)})
ON CONFLICT(review_key) DO UPDATE SET
{", ".join(f"{c} = excluded.{c}" for c in _MUTABLE)}
"""


@dataclass
class UpsertStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    duplicates: int = 0


def _row(review: Review) -> tuple:
    return (
        review.review_key,
        review.source,
        review.rating,
        review.title,
        review.text,
        review.review_date.isoformat(),
        review.app_version,
        review.language,
        review.word_count,
        int(review.pii_flag),
        int(review.low_content),
        review.ingested_at.isoformat(),
    )


def upsert_reviews(conn: sqlite3.Connection, reviews: Iterable[Review]) -> UpsertStats:
    """Insert or update reviews by key, keeping the original `ingested_at`.

    A review whose text duplicates a different stored review is skipped.
    """
    stats = UpsertStats()
    existing: dict[str, tuple] = {}
    by_hash: dict[str, str] = {}
    for row in conn.execute(f"SELECT {', '.join(_COLUMNS)} FROM reviews"):
        values = tuple(row)
        existing[values[0]] = values
        digest = near_duplicate_key(values[4])
        if digest is not None:
            by_hash[digest] = values[0]

    for review in reviews:
        values = _row(review)
        key = review.review_key
        digest = near_duplicate_key(review.text)
        if digest is not None and by_hash.get(digest, key) != key:
            stats.duplicates += 1
            continue

        current = existing.get(key)
        if current is not None:
            if current[:-1] == values[:-1]:
                stats.unchanged += 1
                continue
            old = near_duplicate_key(current[4])
            if old is not None:
                by_hash.pop(old, None)
            values = (*values[:-1], current[-1])
            stats.updated += 1
        else:
            stats.inserted += 1

        conn.execute(_UPSERT, values)
        existing[key] = values
        if digest is not None:
            by_hash[digest] = key
    return stats


def delete_reviews(conn: sqlite3.Connection, keys: Iterable[str]) -> int:
    keys = [(k,) for k in keys]
    before = conn.total_changes
    conn.executemany("DELETE FROM reviews WHERE review_key = ?", keys)
    return conn.total_changes - before


def load_reviews(
    conn: sqlite3.Connection, start: date | None = None, end: date | None = None
) -> list[Review]:
    query = f"SELECT {', '.join(_COLUMNS)} FROM reviews WHERE 1=1"
    params: list[str] = []
    if start is not None:
        query += " AND review_date >= ?"
        params.append(start.isoformat())
    if end is not None:
        query += " AND review_date <= ?"
        params.append(end.isoformat())
    query += " ORDER BY review_date, review_key"
    return [
        Review(**dict(zip(_COLUMNS, tuple(row), strict=True)))
        for row in conn.execute(query, params)
    ]
