from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from analysis_helpers import review
from pydantic import BaseModel

from pulse.analysis.rank import rank_themes
from pulse.config import Settings, load_settings, load_taxonomy
from pulse.models import Review, ReviewTheme
from pulse.run import Window
from pulse.store.db import session
from pulse.store.reviews import upsert_reviews
from pulse.store.themes import save_analysis

FIXTURES = Path(__file__).parent / "fixtures"
RUN = "2026-W52"
SPAN = Window(date(2026, 10, 4), date(2026, 12, 27))


def fixture_reviews() -> list[tuple[Review, str]]:
    rows = json.loads((FIXTURES / "compose_reviews.json").read_text())
    return [(review(r["key"], r["text"], r["rating"]), r["theme"]) for r in rows]


def seed_run(root: Path, extra: list[tuple[Review, str]] | None = None) -> Settings:
    settings = load_settings(root)
    rows = fixture_reviews() + list(extra or [])
    groups: dict[str, list[Review]] = defaultdict(list)
    for r, theme_id in rows:
        groups[theme_id].append(r)
    themes = rank_themes(
        RUN,
        groups,
        load_taxonomy(settings),
        settings.pulse.analysis.ranking_weights,
        SPAN.end,
    )
    assignments = [
        ReviewTheme(run_id=RUN, review_key=r.review_key, theme_id=t, confidence=0.9)
        for r, t in rows
    ]
    with session(settings.db_path) as conn:
        upsert_reviews(conn, [r for r, _ in rows])
        save_analysis(conn, RUN, SPAN, themes, assignments, {"run_id": RUN})
    return settings


def recorded() -> dict[str, Any]:
    return json.loads((FIXTURES / "llm_responses.json").read_text())


class FakeLLM:
    """Replays recorded responses per schema and keeps every prompt it receives."""

    provider = "fake"
    model = "fake-model"

    def __init__(self, overrides: dict[str, list[Any]] | None = None) -> None:
        self.responses = recorded()
        self.overrides = {k: list(v) for k, v in (overrides or {}).items()}
        self.prompts: list[tuple[str, str]] = []
        self.tokens_used = 0

    def complete_json(self, prompt: str, schema: type[BaseModel]) -> Any:
        name = schema.__name__
        self.prompts.append((name, prompt))
        self.tokens_used += 100
        queue = self.overrides.get(name)
        payload = queue.pop(0) if queue else self.responses[name]
        if isinstance(payload, Exception):
            raise payload
        return schema.model_validate(payload)

    def calls(self, name: str) -> list[str]:
        return [p for n, p in self.prompts if n == name]
