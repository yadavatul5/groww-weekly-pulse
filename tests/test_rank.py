from __future__ import annotations

from datetime import date

import pytest
from analysis_helpers import review, theme

from pulse.analysis.rank import rank_themes, theme_score
from pulse.config import RankingWeights, Taxonomy

END = date(2026, 12, 27)
RECENT = date(2026, 12, 14)  # first day of the 14-day recency window
OLD = date(2026, 12, 13)

TAXONOMY = Taxonomy(
    version="t",
    themes=[theme("alpha", "apple"), theme("beta", "banana"), theme("gamma", "cherry")],
    generic_examples=["nothing"],
)


def test_theme_score() -> None:
    assert theme_score(0.4, 0.5, 0.2, RankingWeights()) == pytest.approx(0.39)


def test_ranking_matches_hand_computed_fixture() -> None:
    groups = {
        "alpha": [
            review("a1", "x", 1, RECENT),
            review("a2", "x", 2, OLD),
            review("a3", "x", 5, OLD),
        ],
        "beta": [review("b1", "x", 1, END)],
        "other": [review(f"o{i}", "x", 1, END) for i in range(10)],
        "gamma": [],
    }
    ranked = rank_themes(
        "2026-W52", groups, TAXONOMY, RankingWeights(), END, previous_shares={"alpha": 0.5}
    )
    by_id = {t.theme_id: t for t in ranked}
    assert set(by_id) == {"alpha", "beta"}

    alpha, beta = by_id["alpha"], by_id["beta"]
    assert alpha.volume_share == pytest.approx(0.75)
    assert alpha.neg_share == pytest.approx(2 / 3)
    assert alpha.recency == pytest.approx(1 / 3)
    assert alpha.avg_rating == pytest.approx(8 / 3)
    assert alpha.score == pytest.approx(0.5 * 0.75 + 0.3 * 2 / 3 + 0.2 / 3)
    assert alpha.share_delta == pytest.approx(0.25)

    assert beta.score == pytest.approx(0.5 * 0.25 + 0.3 + 0.2)
    assert beta.share_delta is None
    assert [(t.theme_id, t.rank) for t in ranked] == [("alpha", 1), ("beta", 2)]


def test_ranking_uses_configured_weights() -> None:
    groups = {
        "alpha": [review(f"a{i}", "x", 5, OLD) for i in range(3)],
        "beta": [review("b1", "x", 1, OLD)],
    }
    weights = RankingWeights(volume=0.1, negativity=0.9, recency=0.0)
    ranked = rank_themes("2026-W52", groups, TAXONOMY, weights, END)
    assert ranked[0].theme_id == "beta"
