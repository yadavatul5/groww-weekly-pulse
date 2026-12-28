"""Delivery state stored on the `runs` table."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class DeliveryState:
    status: str | None
    doc_id: str | None
    doc_url: str | None
    message_id: str | None
    pending_step: str | None
    delivered_hash: str | None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load_state(conn: sqlite3.Connection, run_id: str) -> DeliveryState | None:
    row = conn.execute(
        "SELECT status, doc_id, doc_url, message_id, pending_step, delivered_hash "
        "FROM runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    return DeliveryState(*row) if row else None


def claim_step(conn: sqlite3.Connection, run_id: str, step: str, content_hash: str) -> bool:
    """Mark a step as started. Returns False if another delivery already took it."""
    column = "doc_id" if step == "append_doc" else "message_id"
    cursor = conn.execute(
        f"""
        UPDATE runs SET pending_step = ?, updated_at = ?,
          delivered_hash = CASE WHEN doc_id IS NULL THEN ? ELSE delivered_hash END
        WHERE run_id = ? AND pending_step IS NULL AND {column} IS NULL
        """,
        (step, _now(), content_hash, run_id),
    )
    return cursor.rowcount == 1


def release_step(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute(
        """
        UPDATE runs SET pending_step = NULL, updated_at = ?,
          delivered_hash = CASE WHEN doc_id IS NULL THEN NULL ELSE delivered_hash END
        WHERE run_id = ?
        """,
        (_now(), run_id),
    )


def record_doc(conn: sqlite3.Connection, run_id: str, doc_id: str, doc_url: str) -> None:
    conn.execute(
        "UPDATE runs SET doc_id = ?, doc_url = ?, pending_step = NULL, updated_at = ? "
        "WHERE run_id = ?",
        (doc_id, doc_url, _now(), run_id),
    )


def record_message(conn: sqlite3.Connection, run_id: str, message_id: str) -> None:
    conn.execute(
        "UPDATE runs SET message_id = ?, pending_step = NULL, updated_at = ? WHERE run_id = ?",
        (message_id, _now(), run_id),
    )


def mark_delivered(conn: sqlite3.Connection, run_id: str, seconds: float | None) -> None:
    row = conn.execute(
        "SELECT manifest_json, doc_url, message_id FROM runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    manifest = json.loads(row[0]) if row[0] else {}
    delivery = dict(manifest.get("delivery") or {})
    delivery.update(doc_url=row[1], message_id=row[2])
    if seconds is not None:
        delivery["seconds"] = round(seconds, 1)
    manifest["delivery"] = delivery
    conn.execute(
        "UPDATE runs SET status = 'delivered', manifest_json = ?, updated_at = ? WHERE run_id = ?",
        (json.dumps(manifest), _now(), run_id),
    )
