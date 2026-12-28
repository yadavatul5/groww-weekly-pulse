"""SQLite connection handling and versioned migrations."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# MIGRATIONS[0] creates version 1; each later entry upgrades by one version.
MIGRATIONS: tuple[str, ...] = (
    SCHEMA_PATH.read_text(encoding="utf-8"),
    """
    ALTER TABLE themes ADD COLUMN volume_share REAL;
    ALTER TABLE themes ADD COLUMN recency REAL;
    ALTER TABLE themes ADD COLUMN share_delta REAL;

    CREATE TABLE embeddings (
      review_key  TEXT NOT NULL REFERENCES reviews (review_key) ON DELETE CASCADE,
      model       TEXT NOT NULL,
      text_hash   TEXT NOT NULL,
      dim         INTEGER NOT NULL,
      vectors     BLOB NOT NULL,
      PRIMARY KEY (review_key, model)
    );
    """,
    """
    CREATE TABLE llm_usage (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      provider    TEXT NOT NULL,
      model       TEXT NOT NULL,
      created_at  REAL NOT NULL,              -- Unix seconds
      tokens      INTEGER NOT NULL
    );
    CREATE INDEX idx_llm_usage_created_at ON llm_usage (provider, model, created_at);
    """,
    """
    ALTER TABLE runs RENAME COLUMN draft_id TO message_id;
    -- A delivery step that was started and has no confirmed outcome.
    ALTER TABLE runs ADD COLUMN pending_step TEXT;
    -- Hash of the note that was appended to the doc.
    ALTER TABLE runs ADD COLUMN delivered_hash TEXT;
    """,
)
LATEST_VERSION = len(MIGRATIONS)


class MigrationError(RuntimeError):
    pass


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection, migrations: Sequence[str] = MIGRATIONS) -> int:
    """Apply pending migrations in order, each in its own transaction."""
    current = schema_version(conn)
    if current > len(migrations):
        raise MigrationError(
            f"database schema version {current} is newer than supported version {len(migrations)}"
        )
    for version in range(current + 1, len(migrations) + 1):
        script = migrations[version - 1]
        try:
            conn.executescript(f"BEGIN;\n{script}\n;\nPRAGMA user_version = {version};\nCOMMIT;")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.rollback()
            raise MigrationError(f"migration to version {version} failed: {exc}") from exc
    return schema_version(conn)


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database, creating and migrating it as needed."""
    if str(path) != ":memory:":
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def session(path: Path | str) -> Iterator[sqlite3.Connection]:
    """Yield a connection that commits on success, rolls back on error, and always closes."""
    conn = connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def check_writable(path: Path) -> int:
    """Open and migrate the database, verify a write succeeds, and return the schema version."""
    conn = connect(path)
    try:
        version = schema_version(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            # SQLite opens read-only files silently, so probe with a write and roll it back.
            conn.execute("CREATE TABLE _pulse_write_probe (x INTEGER)")
        finally:
            conn.execute("ROLLBACK")
        return version
    finally:
        conn.close()
