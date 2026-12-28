"""Theme ranking."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from pulse.config import OTHER_THEME, RankingWeights, Taxonomy
from pulse.models import Review, Theme


def theme_score(volume_share: float, neg_share: float, recency: float, w: RankingWeights) -> float:
    return w.volume * volume_share + w.negativity * neg_share + w.recency * recency


def rank_themes(
    run_id: str,
    groups: Mapping[str, Sequence[Review]],
    taxonomy: Taxonomy,
    weights: RankingWeights,
    window_end: date,
    recency_days: int = 14,
    previous_shares: Mapping[str, float] | None = None,
) -> list[Theme]:
    """Score and rank themes. `other` and empty themes are ignored."""
    previous_shares = previous_shares or {}
    order = {t.theme_id: i for i, t in enumerate(taxonomy.themes)}
    members = {k: list(v) for k, v in groups.items() if k != OTHER_THEME and v}
    total = sum(len(v) for v in members.values())
    recent_from = window_end - timedelta(days=recency_days - 1)

    themes: list[Theme] = []
    for theme_id, reviews in members.items():
        definition = taxonomy.get(theme_id)
        count = len(reviews)
        ratings = [r.rating for r in reviews if r.rating is not None]
        volume = count / total
        neg = sum(r <= 2 for r in ratings) / count
        recency = sum(r.review_date >= recent_from for r in reviews) / count
        previous = previous_shares.get(theme_id)
        themes.append(
            Theme(
                run_id=run_id,
                theme_id=theme_id,
                label=definition.label,
                description=definition.description,
                review_count=count,
                avg_rating=sum(ratings) / len(ratings) if ratings else None,
                volume_share=volume,
                neg_share=neg,
                recency=recency,
                share_delta=None if previous is None else volume - previous,
                score=theme_score(volume, neg, recency, weights),
            )
        )

    themes.sort(key=lambda t: (-(t.score or 0.0), -t.review_count, order[t.theme_id]))
    for position, theme in enumerate(themes, start=1):
        theme.rank = position
    return themes
