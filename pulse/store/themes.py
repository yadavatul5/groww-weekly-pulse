"""Read and write runs, themes, and review assignments."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, date, datetime

from pulse.models import ReviewTheme, Theme
from pulse.run import Window

_THEME_COLUMNS = (
    "run_id",
    "theme_id",
    "label",
    "description",
    "review_count",
    "avg_rating",
    "volume_share",
    "neg_share",
    "recency",
    "share_delta",
    "score",
    "rank",
)


def stored_window(conn: sqlite3.Connection, run_id: str) -> Window | None:
    row = conn.execute(
        "SELECT window_start, window_end FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None or not row[0] or not row[1]:
        return None
    return Window(date.fromisoformat(row[0]), date.fromisoformat(row[1]))


def save_analysis(
    conn: sqlite3.Connection,
    run_id: str,
    span: Window,
    themes: Iterable[Theme],
    assignments: Iterable[ReviewTheme],
    manifest: dict,
) -> None:
    """Replace the themes and assignments of a run, keeping its delivery IDs."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    row = conn.execute("SELECT manifest_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    merged = json.loads(row[0]) if row and row[0] else {}
    for key, value in manifest.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    conn.execute(
        """
        INSERT INTO runs (run_id, window_start, window_end, status, manifest_json,
                          created_at, updated_at)
        VALUES (?, ?, ?, 'running', ?, ?, ?)
        ON CONFLICT(run_id) DO UPDATE SET
          window_start = excluded.window_start,
          window_end = excluded.window_end,
          status = excluded.status,
          manifest_json = excluded.manifest_json,
          updated_at = excluded.updated_at
        """,
        (run_id, span.start.isoformat(), span.end.isoformat(), json.dumps(merged), now, now),
    )
    conn.execute("DELETE FROM themes WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM review_themes WHERE run_id = ?", (run_id,))
    conn.executemany(
        f"INSERT INTO themes ({', '.join(_THEME_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in _THEME_COLUMNS)})",
        [tuple(getattr(t, c) for c in _THEME_COLUMNS) for t in themes],
    )
    conn.executemany(
        "INSERT INTO review_themes (run_id, review_key, theme_id, confidence) VALUES (?, ?, ?, ?)",
        [(a.run_id, a.review_key, a.theme_id, a.confidence) for a in assignments],
    )


def load_themes(conn: sqlite3.Connection, run_id: str) -> list[Theme]:
    rows = conn.execute(
        f"SELECT {', '.join(_THEME_COLUMNS)} FROM themes WHERE run_id = ? ORDER BY rank",
        (run_id,),
    )
    return [Theme(**dict(zip(_THEME_COLUMNS, tuple(r), strict=True))) for r in rows]


def load_assignments(conn: sqlite3.Connection, run_id: str) -> list[ReviewTheme]:
    rows = conn.execute(
        "SELECT run_id, review_key, theme_id, confidence FROM review_themes "
        "WHERE run_id = ? ORDER BY review_key",
        (run_id,),
    )
    return [ReviewTheme(run_id=r[0], review_key=r[1], theme_id=r[2], confidence=r[3]) for r in rows]
