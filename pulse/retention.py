"""Delete review text and run outputs past the retention period."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pulse.config import Settings
from pulse.run import local_date, week_start
from pulse.store.db import connect, session

RETENTION_WEEKS = 16


@dataclass(frozen=True)
class PruneResult:
    cutoff: date
    reviews: int
    outputs: int
    logs: int


def _expired(run_id: str, cutoff: date) -> bool:
    try:
        return week_start(run_id) + timedelta(days=6) < cutoff
    except ValueError:
        return False


def prune(settings: Settings, today: date | None = None) -> PruneResult:
    """Remove data older than `RETENTION_WEEKS`. Run rows stay as delivery history."""
    today = today or local_date(timezone=settings.pulse.window.timezone)
    cutoff = today - timedelta(weeks=RETENTION_WEEKS)
    usage_cutoff = datetime.combine(today - timedelta(days=2), datetime.min.time()).timestamp()

    with session(settings.db_path) as conn:
        old = "SELECT review_key FROM reviews WHERE review_date < ?"
        day = (cutoff.isoformat(),)
        conn.execute(f"DELETE FROM review_themes WHERE review_key IN ({old})", day)
        conn.execute(f"DELETE FROM embeddings WHERE review_key IN ({old})", day)
        reviews = conn.execute("DELETE FROM reviews WHERE review_date < ?", day).rowcount
        conn.execute("DELETE FROM llm_usage WHERE created_at < ?", (usage_cutoff,))
        pending = conn.execute("SELECT run_id FROM runs WHERE pending_step IS NOT NULL")
        protected = {row[0] for row in pending}

    outputs = logs = 0
    out = settings.root / "out"
    if out.is_dir():
        for folder in out.iterdir():
            if folder.is_dir() and folder.name not in protected and _expired(folder.name, cutoff):
                shutil.rmtree(folder)
                outputs += 1
    log_dir = settings.root / "logs"
    if log_dir.is_dir():
        for path in log_dir.glob("*.jsonl"):
            if _expired(path.stem, cutoff):
                path.unlink()
                logs += 1

    if reviews:
        conn = connect(settings.db_path)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
    return PruneResult(cutoff, reviews, outputs, logs)
