from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest
import yaml
from analysis_helpers import FakeEmbedder, NullEmbedder, review, theme
from typer.testing import CliRunner

from pulse.analysis.embed import EmbeddingCache, SemanticScorer
from pulse.analysis.keywords import PhraseMatcher, split_clauses, tokenize
from pulse.analysis.themes import (
    AnalysisError,
    ThemeClassifier,
    analyze,
    analyze_reviews,
    distinctive_terms,
    run_window,
    select_themes,
)
from pulse.cli import app
from pulse.config import (
    AnalysisConfig,
    ConfigError,
    ScoringWeights,
    Taxonomy,
    load_settings,
    load_taxonomy,
)
from pulse.models import Theme
from pulse.run import Window
from pulse.store.db import session
from pulse.store.reviews import delete_reviews, upsert_reviews
from pulse.store.themes import load_assignments, load_themes

SPAN = Window(date(2026, 10, 4), date(2026, 12, 27))


@pytest.fixture
def taxonomy(project: Path) -> Taxonomy:
    return load_taxonomy(load_settings(project))


def classify(taxonomy: Taxonomy, text: str, rating: int = 1, embedder=None) -> str:
    classifier = ThemeClassifier(taxonomy, AnalysisConfig(), embedder or FakeEmbedder())
    return classifier.classify([review("k", text, rating)])[0].theme_id


# Keywords and clauses


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The brokerage is high", 0.8),
        ("BROKERAGE!", 0.8),
        ("my stop loss failed", 0.9),
        ("my stop-loss failed", 0.9),
        ("F & O trading", 0.5),
        ("f&o trading", 0.5),
        ("slippage and siphon", 0.0),
        ("stop the loss", 0.0),
        ("brokerages", 0.0),
    ],
)
def test_keyword_matching(text: str, expected: float) -> None:
    matcher = PhraseMatcher({"brokerage": 0.8, "stop loss": 0.9, "sip": 1.0, "f&o": 0.5})
    assert matcher.score(tokenize(text)) == pytest.approx(expected)


def test_keyword_score_is_capped_and_longest_phrase_wins() -> None:
    matcher = PhraseMatcher({"customer support": 0.7, "support": 0.5, "ticket": 0.6})
    assert matcher.score(tokenize("customer support")) == pytest.approx(0.7)
    assert matcher.score(tokenize("customer support ticket")) == 1.0


def test_clause_splitting_and_complaints() -> None:
    clauses = split_clauses("Good app, but brokerage is 1.5 times too high. Please fix it.", 5)
    assert [c.text for c in clauses] == [
        "Good app",
        "but brokerage is 1.5 times too high",
        "Please fix it",
    ]
    assert [c.complaint for c in clauses] == [False, True, True]


def test_negative_review_clauses_are_complaints_unless_praise() -> None:
    clauses = split_clauses("The design is nice. The chart is blank.", 1)
    assert [c.complaint for c in clauses] == [False, True]


def test_negated_complaint_is_not_a_complaint() -> None:
    assert not split_clauses("No issues at all with this app", 5)[0].complaint


# Classification


def test_complaint_inside_praise_decides_theme(taxonomy: Taxonomy) -> None:
    assert classify(taxonomy, "Good app, but brokerage is too high", 5) == "charges"
    text = "The charts and order execution are excellent, but the brokerage is too high"
    assert classify(taxonomy, text, 4, NullEmbedder()) == "charges"


def test_support_yields_to_the_underlying_issue(taxonomy: Taxonomy) -> None:
    text = "My withdrawal is stuck for a week and customer support has not replied"
    assert classify(taxonomy, text, 1, NullEmbedder()) == "money_account"
    assert classify(taxonomy, "Customer support never responds to my tickets", 1) == "support"


def test_request_about_an_area_goes_to_that_area(taxonomy: Taxonomy) -> None:
    text = "Please add a feature for daily SIP in mutual funds"
    assert classify(taxonomy, text, 4, NullEmbedder()) == "mutual_funds"


@pytest.mark.parametrize(
    ("text", "rating"),
    [
        ("Very good app, easy to use and beginner friendly.", 5),
        ("Worst app ever, do not download this.", 1),
        ("I have been here since last year with my friends", 3),
    ],
)
def test_generic_and_low_confidence_reviews_go_to_other(
    taxonomy: Taxonomy, text: str, rating: int
) -> None:
    assert classify(taxonomy, text, rating) == "other"


def test_ties_go_to_the_earliest_mention() -> None:
    tax = Taxonomy(
        version="t",
        themes=[theme("alpha", "apple"), theme("beta", "banana"), theme("gamma", "cherry")],
        generic_examples=["nothing here"],
    )
    assert classify(tax, "banana is bad. apple is bad.", 1, NullEmbedder()) == "beta"
    assert classify(tax, "banana and apple are bad", 1, NullEmbedder()) == "alpha"


def test_semantic_score_is_zero_when_generic_is_closer() -> None:
    tax = Taxonomy(
        version="t",
        themes=[theme("alpha", "apple"), theme("beta", "banana"), theme("gamma", "cherry")],
        generic_examples=["lovely lovely lovely"],
    )
    embedder = FakeEmbedder()
    scorer = SemanticScorer(tax, embedder, ScoringWeights())
    scores = scorer.score(embedder.encode(["apple example number 1", "lovely lovely lovely"]))
    assert scores[0, 0] == pytest.approx(1.0)
    assert not scores[1].any()


def test_embedding_cache(tmp_path: Path) -> None:
    embedder = FakeEmbedder()
    with session(tmp_path / "db.sqlite") as conn:
        upsert_reviews(conn, [review("a", "one two three")])
        cache = EmbeddingCache(conn, embedder)
        first = cache.embed_reviews([("a", ["one", "two"])])[0]
        second = cache.embed_reviews([("a", ["one", "two"])])[0]
        assert embedder.calls == 1
        np.testing.assert_array_equal(first, second)
        cache.embed_reviews([("a", ["changed"])])
        assert embedder.calls == 2
        delete_reviews(conn, ["a"])
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0


# Selection and persistence


def _seven_theme_taxonomy() -> Taxonomy:
    words = ["apple", "banana", "cherry", "damson", "elder", "fig", "grape"]
    return Taxonomy(
        version="t",
        themes=[theme(f"t{i}", w) for i, w in enumerate(words)],
        generic_examples=["nothing here"],
    )


def test_theme_cap_and_reassignment() -> None:
    tax = _seven_theme_taxonomy()
    words = [next(iter(t.keywords)) for t in tax.themes]
    reviews = []
    for i, word in enumerate(words):
        for j in range(20 - 2 * i):
            reviews.append(review(f"{i}-{j}", f"{word} is bad"))
    # Grape (t6) wins on the earliest mention, and apple is its fallback.
    reviews.append(review("fallback", "grape is bad. apple is bad."))
    reviews.append(review("generic", "nothing to say"))

    classifier = ThemeClassifier(tax, AnalysisConfig(max_themes=5), NullEmbedder())
    result = analyze_reviews("2026-W52", SPAN, reviews, classifier)

    kept = [t.theme_id for t in result.themes]
    assert len(kept) == 5
    assert {t.theme_id for t in result.dropped} == {"t5", "t6"}
    assigned = {a.review_key: a.theme_id for a in result.assignments}
    assert len(result.assignments) == len(reviews)
    assert assigned["fallback"] == "t0"
    assert assigned["6-0"] == "other"
    assert set(assigned.values()) <= {*kept, "other"}
    assert "other" not in kept
    assert sum(t.volume_share for t in result.themes) == pytest.approx(1.0)


def _ranked(*shares: float) -> list[Theme]:
    return [
        Theme(run_id="r", theme_id=f"t{i}", label=f"T{i}", volume_share=s, rank=i + 1)
        for i, s in enumerate(shares)
    ]


def test_small_themes_are_dropped_but_top_three_remain() -> None:
    config = AnalysisConfig()
    assert select_themes(_ranked(0.5, 0.3, 0.1, 0.08, 0.02), config) == ["t0", "t1", "t2", "t3"]
    assert select_themes(_ranked(0.95, 0.02, 0.02, 0.01), config) == ["t0", "t1", "t2"]


def _seed(project: Path) -> list:
    texts = [
        "The app keeps lagging and crashing every morning",
        "My stop loss order was not executed at the right price",
        "Brokerage charges are far too high on every order",
        "Customer support never responds to my complaints",
        "My withdrawal has not been credited to my bank account",
        "My SIP was skipped and the mutual fund units are missing",
        "Please add a landscape mode for tablets",
        "Very good app, easy to use and beginner friendly.",
    ]
    reviews = [review(f"r{i}", t, 5 if i == 7 else 1) for i, t in enumerate(texts)]
    with session(project / "data" / "pulse.db") as conn:
        upsert_reviews(conn, reviews)
    return reviews


def test_analyze_persists_idempotently(project: Path) -> None:
    reviews = _seed(project)
    settings = load_settings(project)
    first = analyze(settings, "2026-W52", FakeEmbedder())
    analyze(settings, "2026-W52", FakeEmbedder())
    with session(settings.db_path) as conn:
        themes = load_themes(conn, "2026-W52")
        assignments = load_assignments(conn, "2026-W52")
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert themes == first.themes
    assert len(themes) == 7
    assert "other" not in {t.theme_id for t in themes}
    assert sorted(a.review_key for a in assignments) == sorted(r.review_key for r in reviews)


def test_week_over_week_delta(project: Path) -> None:
    _seed(project)
    settings = load_settings(project)
    with session(settings.db_path) as conn:
        conn.execute("UPDATE reviews SET review_date = '2026-12-10'")
    analyze(settings, "2026-W51", FakeEmbedder())
    result = analyze(settings, "2026-W52", FakeEmbedder())
    assert all(t.share_delta == pytest.approx(0.0) for t in result.themes)


def test_analyze_without_reviews_fails(project: Path) -> None:
    with pytest.raises(AnalysisError, match="pulse ingest"):
        analyze(load_settings(project), "2026-W52", FakeEmbedder())


def test_run_window() -> None:
    assert run_window("2026-W52", 12, date(2026, 12, 23)).end == date(2026, 12, 23)
    assert run_window("2026-W51", 12, date(2026, 12, 27)).end == date(2026, 12, 20)


def test_other_terms_exclude_pii(taxonomy: Taxonomy) -> None:
    classifier = ThemeClassifier(taxonomy, AnalysisConfig(), NullEmbedder())
    reviews = [review(f"o{i}", f"privacy leakage everywhere number {i}") for i in range(4)]
    reviews += [review(f"c{i}", f"brokerage is too high {i}") for i in range(4)]
    reviews += [review(f"p{i}", f"secretname wrote this {i}", pii=True) for i in range(4)] + [
        review(f"q{i}", f"mail leaky{i}@example.com about hiddenword") for i in range(4)
    ]
    terms = [t for t, _ in distinctive_terms(classifier.classify(reviews))]
    assert "privacy" in terms
    assert not any(w in t for t in terms for w in ("secretname", "hiddenword", "example"))


# Config and CLI


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["themes"][0].update(theme_id="other"), "reserved"),
        (lambda d: d["themes"][1].update(theme_id=d["themes"][0]["theme_id"]), "duplicate"),
        (lambda d: d["themes"][0].update(examples=["one"]), "at least 5"),
        (lambda d: d["themes"][0].update(keywords={"x": 2}), "keyword weights"),
        (lambda d: d["themes"][0].update(keywords={True: 0.5}), "non-empty strings"),
        (lambda d: d.pop("version"), "version"),
    ],
)
def test_invalid_taxonomy_rejected(project: Path, mutate, message: str) -> None:
    path = project / "config" / "themes.yaml"
    data = yaml.safe_load(path.read_text())
    mutate(data)
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match=message):
        load_taxonomy(load_settings(project))


def test_cli_analyze(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(project)
    monkeypatch.setattr(
        "pulse.analysis.embed.SentenceTransformerEmbedder", lambda m: FakeEmbedder()
    )
    result = CliRunner().invoke(app, ["analyze", "--run", "2026-W52"])
    assert result.exit_code == 0, result.output
    for heading in ("Rank", "Theme", "Count", "Share", "Avg", "Neg", "Score"):
        assert heading in result.output
    assert "Other: 1" in result.output
    assert "Dropped candidates: none" in result.output


def test_cli_analyze_reports_bad_taxonomy(project: Path) -> None:
    (project / "config" / "themes.yaml").write_text("version: [")
    result = CliRunner().invoke(app, ["analyze", "--run", "2026-W52"])
    assert result.exit_code == 1
    assert "themes.yaml" in result.output
