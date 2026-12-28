"""Persistent rate limiting for LLM requests."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pulse.config import LLMLimits
from pulse.store.db import connect

MINUTE = 60.0
DAY = 86_400.0


class RateLimitError(RuntimeError):
    """Raised when a request cannot fit within the configured LLM limits."""


@dataclass(frozen=True)
class Usage:
    requests_minute: int
    tokens_minute: int
    requests_day: int
    tokens_day: int


class RateLimiter:
    """Tracks requests and tokens in SQLite so limits hold across processes."""

    def __init__(
        self,
        path: Path | str,
        provider: str,
        model: str,
        limits: LLMLimits,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        on_wait: Callable[[float], None] | None = None,
    ) -> None:
        self._conn = connect(path)
        self._conn.isolation_level = None
        self._key = (provider, model)
        self.limits = limits
        self._clock = clock
        self._sleep = sleep
        self._on_wait = on_wait

    def close(self) -> None:
        self._conn.close()

    def _rows(self, now: float) -> list[tuple[float, int]]:
        rows = self._conn.execute(
            "SELECT created_at, tokens FROM llm_usage "
            "WHERE provider = ? AND model = ? AND created_at > ? ORDER BY created_at",
            (*self._key, now - DAY),
        )
        return [(r[0], r[1]) for r in rows]

    def usage(self) -> Usage:
        now = self._clock()
        rows = self._rows(now)
        recent = [t for at, t in rows if at > now - MINUTE]
        return Usage(len(recent), sum(recent), len(rows), sum(t for _, t in rows))

    def acquire(self, tokens: int) -> int:
        """Reserve one request of `tokens`, waiting out the per-minute limits if needed."""
        lim = self.limits
        if tokens > lim.tokens_per_minute:
            raise RateLimitError(
                f"request needs about {tokens} tokens, above the "
                f"{lim.tokens_per_minute} tokens-per-minute limit"
            )
        while True:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                now = self._clock()
                self._conn.execute("DELETE FROM llm_usage WHERE created_at <= ?", (now - DAY,))
                rows = self._rows(now)
                day_tokens = sum(t for _, t in rows)
                if len(rows) >= lim.requests_per_day:
                    raise RateLimitError(
                        f"daily LLM limit reached: {len(rows)}/{lim.requests_per_day} requests "
                        "in the last 24 hours"
                    )
                if day_tokens + tokens > lim.tokens_per_day:
                    raise RateLimitError(
                        f"daily LLM limit reached: {day_tokens}/{lim.tokens_per_day} tokens used "
                        f"in the last 24 hours and this request needs about {tokens}"
                    )

                recent = [(at, t) for at, t in rows if at > now - MINUTE]
                wait = self._wait_needed(recent, tokens, now)
                if wait <= 0:
                    cursor = self._conn.execute(
                        "INSERT INTO llm_usage (provider, model, created_at, tokens) "
                        "VALUES (?, ?, ?, ?)",
                        (*self._key, now, tokens),
                    )
                    self._conn.execute("COMMIT")
                    return int(cursor.lastrowid or 0)
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            if self._on_wait:
                self._on_wait(wait)
            self._sleep(wait)

    def _wait_needed(self, recent: list[tuple[float, int]], tokens: int, now: float) -> float:
        lim = self.limits
        count = len(recent)
        used = sum(t for _, t in recent)
        for at, spent in recent:
            if count < lim.requests_per_minute and used + tokens <= lim.tokens_per_minute:
                break
            count -= 1
            used -= spent
            if count < lim.requests_per_minute and used + tokens <= lim.tokens_per_minute:
                return at + MINUTE - now + 0.05
        return 0.0

    def settle(self, reservation: int, tokens: int) -> None:
        """Replace a reservation with the tokens actually used."""
        self._conn.execute("UPDATE llm_usage SET tokens = ? WHERE id = ?", (tokens, reservation))
