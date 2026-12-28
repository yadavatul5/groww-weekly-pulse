from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pulse.store.db import (
    LATEST_VERSION,
    MIGRATIONS,
    MigrationError,
    check_writable,
    connect,
    migrate,
    schema_version,
    session,
)

IDENTITY_DENYLIST = ("user", "name", "avatar", "device", "email")


def tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    return sorted(row[0] for row in rows)


def test_creates_schema(tmp_path: Path) -> None:
    with session(tmp_path / "data" / "pulse.db") as conn:
        assert tables(conn) == [
            "embeddings",
            "llm_usage",
            "review_themes",
            "reviews",
            "runs",
            "themes",
        ]
        assert schema_version(conn) == LATEST_VERSION


def test_schema_has_no_identity_columns() -> None:
    with session(":memory:") as conn:
        for table in tables(conn):
            for column in conn.execute(f"PRAGMA table_info({table})"):
                name = column["name"].lower()
                hits = [word for word in IDENTITY_DENYLIST if word in name]
                assert not hits, f"{table}.{name} matches identity denylist {hits}"


def test_reopen_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "pulse.db"
    with session(path) as conn:
        conn.execute("INSERT INTO runs (run_id) VALUES ('2026-W52')")
    with session(path) as conn:
        assert conn.execute("SELECT run_id FROM runs").fetchone()[0] == "2026-W52"
        assert schema_version(conn) == LATEST_VERSION


def test_applies_pending_migrations() -> None:
    conn = connect(":memory:")
    migrations = (*MIGRATIONS, "ALTER TABLE runs ADD COLUMN note TEXT")
    assert migrate(conn, migrations) == LATEST_VERSION + 1
    assert migrate(conn, migrations) == LATEST_VERSION + 1
    conn.close()


def test_failed_migration_rolls_back() -> None:
    conn = connect(":memory:")
    bad = (*MIGRATIONS, "CREATE TABLE extra (x INTEGER); INSERT INTO missing VALUES (1);")
    with pytest.raises(MigrationError, match="failed"):
        migrate(conn, bad)
    assert schema_version(conn) == LATEST_VERSION
    assert "extra" not in tables(conn)
    conn.close()


def test_newer_schema_rejected(tmp_path: Path) -> None:
    path = tmp_path / "pulse.db"
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {LATEST_VERSION + 1}")
    raw.close()
    with pytest.raises(MigrationError, match="newer"):
        connect(path)


def test_session_rolls_back_on_error(tmp_path: Path) -> None:
    path = tmp_path / "pulse.db"
    with pytest.raises(RuntimeError), session(path) as conn:
        conn.execute("INSERT INTO runs (run_id) VALUES ('2026-W52')")
        raise RuntimeError("boom")
    with session(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_check_writable_leaves_no_trace(tmp_path: Path) -> None:
    path = tmp_path / "pulse.db"
    assert check_writable(path) == LATEST_VERSION
    with session(path) as conn:
        assert "_pulse_write_probe" not in tables(conn)
