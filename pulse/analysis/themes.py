"""Theme classification and selection of the themes kept for a run."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np

from pulse.analysis.embed import Embedder, EmbeddingCache, SemanticScorer
from pulse.analysis.keywords import Clause, PhraseMatcher, split_clauses
from pulse.analysis.rank import rank_themes
from pulse.config import OTHER_THEME, AnalysisConfig, Settings, Taxonomy, load_taxonomy
from pulse.models import Review, ReviewTheme, Theme
from pulse.process.pii import detect_pii
from pulse.run import Window, local_date, previous_run_id, week_start, window
from pulse.store.db import session
from pulse.store.reviews import load_reviews
from pulse.store.themes import load_themes, save_analysis, stored_window

_TERM_STOPWORDS = frozenset(
    {
        "app",
        "apps",
        "application",
        "groww",
        "grow",
        "don",
        "doesn",
        "didn",
        "isn",
        "wasn",
        "won",
        "just",
        "like",
        "use",
        "using",
        "used",
        "really",
        "got",
        "getting",
        "make",
        "time",
        "times",
        "day",
        "days",
        "people",
        "thing",
        "things",
        "want",
        "need",
        "know",
        "say",
        "said",
        "going",
        "come",
        "came",
        "way",
        "lot",
        "lots",
        "also",
        "even",
        "still",
        "worst",
        "bad",
        "poor",
        "good",
        "experience",
        "star",
        "stars",
        "rating",
        "review",
        "platform",
        "company",
        "guys",
        "team",
        "please",
        "pls",
        "kindly",
        "thank",
        "thanks",
    }
)


class AnalysisError(RuntimeError):
    pass


@dataclass
class Classification:
    review: Review
    clauses: list[Clause]
    scores: np.ndarray  # one score per candidate theme, capped at 1
    strength: np.ndarray  # uncapped evidence used to order candidates
    first_mention: np.ndarray  # clause index of each theme's first mention
    vectors: np.ndarray
    theme_id: str = OTHER_THEME
    confidence: float = 0.0


class ThemeClassifier:
    def __init__(
        self,
        taxonomy: Taxonomy,
        config: AnalysisConfig,
        embedder: Embedder,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.taxonomy = taxonomy
        self.config = config
        self.ids = [t.theme_id for t in taxonomy.themes]
        self._priority = np.array([t.priority for t in taxonomy.themes])
        self._matchers = [PhraseMatcher(t.keywords) for t in taxonomy.themes]
        self._semantic = SemanticScorer(taxonomy, embedder, config.scoring)
        self._cache = EmbeddingCache(conn, embedder)

    def classify(self, reviews: Sequence[Review]) -> list[Classification]:
        clauses = [split_clauses(r.text, r.rating) for r in reviews]
        vectors = self._cache.embed_reviews(
            [(r.review_key, [c.text for c in cs]) for r, cs in zip(reviews, clauses, strict=True)]
        )
        results = []
        for review, cs, vecs in zip(reviews, clauses, vectors, strict=True):
            scores, strength, first = self._score(cs, vecs)
            result = Classification(review, cs, scores, strength, first, vecs)
            result.theme_id, result.confidence = self.pick(result)
            results.append(result)
        return results

    def _score(
        self, clauses: list[Clause], vectors: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = len(self.ids)
        if not clauses:
            return np.zeros(n), np.zeros(n), np.zeros(n, dtype=int)
        w = self.config.scoring
        threshold = self.config.min_confidence
        raw_keyword = np.array(
            [[sum(m.matches(c.tokens).values()) for m in self._matchers] for c in clauses]
        )
        keyword = np.minimum(raw_keyword, 1.0)
        semantic = self._semantic.score(vectors).astype(np.float64)
        combined = np.minimum(
            1.0,
            np.maximum(keyword, w.semantic_weight * semantic)
            + w.agreement_weight * np.minimum(keyword, semantic),
        )
        evidence = combined + w.keyword_overflow * np.maximum(raw_keyword - 1.0, 0.0)

        complaint = np.array([c.complaint for c in clauses])
        # Discount praise only when a complaint clause names some theme.
        if complaint.any() and combined[complaint].max() >= threshold:
            combined[~complaint] *= w.praise_weight
            evidence[~complaint] *= w.praise_weight

        best = combined.max(axis=0)
        mentions = combined >= threshold
        extra = np.maximum(mentions.sum(axis=0) - 1, 0)
        bonus = np.minimum(extra * w.clause_bonus, w.max_clause_bonus)
        scores = np.round(np.minimum(1.0, best + bonus), 6)
        strength = np.round(evidence.max(axis=0) + extra * w.clause_bonus, 6)
        first = np.where(mentions.any(axis=0), mentions.argmax(axis=0), combined.argmax(axis=0))
        return scores, strength, first

    def pick(
        self, result: Classification, allowed: Collection[str] | None = None
    ) -> tuple[str, float]:
        """Return the primary theme and its confidence."""
        candidates = [
            i
            for i, theme_id in enumerate(self.ids)
            if (allowed is None or theme_id in allowed)
            and result.scores[i] >= self.config.min_confidence
        ]
        if not candidates:
            pool = [i for i, t in enumerate(self.ids) if allowed is None or t in allowed]
            best = max((float(result.scores[i]) for i in pool), default=0.0)
            return OTHER_THEME, best
        priority = self._priority if len(candidates) > 1 else np.ones(len(self.ids))
        winner = min(
            candidates,
            key=lambda i: (-(result.strength[i] * priority[i]), result.first_mention[i], i),
        )
        return self.ids[winner], float(result.scores[winner])


def select_themes(ranked: Sequence[Theme], config: AnalysisConfig) -> list[str]:
    """Keep the top candidates, skipping small ones unless needed to reach `top_themes`."""
    eligible = [t.theme_id for t in ranked if (t.volume_share or 0) >= config.min_theme_share]
    if len(eligible) < config.top_themes:
        rest = [t.theme_id for t in ranked if t.theme_id not in eligible]
        eligible += rest[: config.top_themes - len(eligible)]
    return eligible[: config.max_themes]


@dataclass
class AnalysisResult:
    run_id: str
    window: Window
    themes: list[Theme]
    assignments: list[ReviewTheme]
    classifications: list[Classification]
    dropped: list[Theme] = field(default_factory=list)
    other_terms: list[tuple[str, float]] = field(default_factory=list)

    @property
    def other_count(self) -> int:
        return sum(a.theme_id == OTHER_THEME for a in self.assignments)

    @property
    def negative_other_share(self) -> float:
        by_key = {a.review_key: a.theme_id for a in self.assignments}
        negative = [
            c.review.review_key
            for c in self.classifications
            if c.review.rating is not None and c.review.rating <= 2
        ]
        if not negative:
            return 0.0
        return sum(by_key[k] == OTHER_THEME for k in negative) / len(negative)


def _group(results: Sequence[Classification]) -> dict[str, list[Review]]:
    groups: dict[str, list[Review]] = defaultdict(list)
    for r in results:
        groups[r.theme_id].append(r.review)
    return groups


def distinctive_terms(
    results: Sequence[Classification], limit: int = 15, min_reviews: int = 3
) -> list[tuple[str, float]]:
    """Terms over-represented in negative `other` reviews, skipping PII-flagged reviews."""
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, CountVectorizer

    negative = [
        r
        for r in results
        if r.review.rating is not None
        and r.review.rating <= 2
        and not r.review.pii_flag
        and not detect_pii(r.review.text).pii_flag
    ]
    in_other = np.array([r.theme_id == OTHER_THEME for r in negative], dtype=bool)
    if in_other.sum() < min_reviews:
        return []

    stop = sorted(ENGLISH_STOP_WORDS | _TERM_STOPWORDS)
    vectorizer = CountVectorizer(
        ngram_range=(1, 2),
        binary=True,
        stop_words=stop,
        token_pattern=r"(?u)\b[a-z][a-z]{2,}\b",
    )
    try:
        matrix = vectorizer.fit_transform([r.review.text for r in negative])
    except ValueError:  # empty vocabulary
        return []
    other_df = np.asarray(matrix[in_other].sum(axis=0)).ravel()
    rest_df = np.asarray(matrix[~in_other].sum(axis=0)).ravel()
    n_other, n_rest = in_other.sum(), max((~in_other).sum(), 1)
    # Smoothed log-odds of appearing in `other`, weighted by frequency.
    lift = np.log((other_df + 1) / (n_other + 2)) - np.log((rest_df + 1) / (n_rest + 2))
    weight = lift * np.log1p(other_df)
    vocab = vectorizer.get_feature_names_out()
    ranked = sorted(
        (
            (str(vocab[i]), float(weight[i]))
            for i in range(len(vocab))
            if other_df[i] >= min_reviews and lift[i] > 0
        ),
        key=lambda item: (-item[1], item[0]),
    )
    return ranked[:limit]


def analyze_reviews(
    run_id: str,
    span: Window,
    reviews: Sequence[Review],
    classifier: ThemeClassifier,
    previous_shares: dict[str, float] | None = None,
) -> AnalysisResult:
    config, taxonomy = classifier.config, classifier.taxonomy
    results = classifier.classify(reviews)

    def rank(previous: dict[str, float] | None = None) -> list[Theme]:
        return rank_themes(
            run_id,
            _group(results),
            taxonomy,
            config.ranking_weights,
            span.end,
            config.recency_days,
            previous,
        )

    candidates = rank()
    kept = set(select_themes(candidates, config))
    dropped = [t for t in candidates if t.theme_id not in kept]
    reassigned: set[str] = set()
    for r in results:
        if r.theme_id != OTHER_THEME and r.theme_id not in kept:
            r.theme_id, r.confidence = classifier.pick(r, kept)
            if r.theme_id == OTHER_THEME:
                reassigned.add(r.review.review_key)
    # Reviews moved out of dropped candidates are already covered by `dropped`.
    terms = distinctive_terms([r for r in results if r.review.review_key not in reassigned])

    themes = rank(previous_shares)
    assignments = [
        ReviewTheme(
            run_id=run_id,
            review_key=r.review.review_key,
            theme_id=r.theme_id,
            confidence=r.confidence,
        )
        for r in results
    ]
    return AnalysisResult(run_id, span, themes, assignments, results, dropped, terms)


def run_window(run_id: str, weeks: int, today: date) -> Window:
    """Window for a run: ending today in the current week, otherwise on its Sunday."""
    start = week_start(run_id)
    end = min(today, start + timedelta(days=6)) if today >= start else start + timedelta(days=6)
    return window(end, weeks)


def analyze(settings: Settings, run_id: str, embedder: Embedder) -> AnalysisResult:
    """Classify the run's window of stored reviews and persist the result."""
    config = settings.pulse.analysis
    taxonomy = load_taxonomy(settings)
    win = settings.pulse.window
    today = local_date(timezone=win.timezone)
    week_start(run_id)

    with session(settings.db_path) as conn:
        span = stored_window(conn, run_id) or run_window(run_id, win.weeks, today)
        reviews = load_reviews(conn, span.start, span.end)
        if not reviews:
            raise AnalysisError(
                f"no reviews stored between {span.start} and {span.end}; run `pulse ingest` first"
            )
        previous = {
            t.theme_id: t.volume_share
            for t in load_themes(conn, previous_run_id(run_id))
            if t.volume_share is not None
        }
        classifier = ThemeClassifier(taxonomy, config, embedder, conn)
        result = analyze_reviews(run_id, span, reviews, classifier, previous)
        save_analysis(
            conn,
            run_id,
            span,
            result.themes,
            result.assignments,
            {
                "run_id": run_id,
                "window": {"start": span.start.isoformat(), "end": span.end.isoformat()},
                "counts": {
                    "classified": len(result.assignments) - result.other_count,
                    "other": result.other_count,
                },
                "themes": [
                    {"label": t.label, "count": t.review_count, "score": round(t.score or 0, 4)}
                    for t in result.themes
                ],
                "analysis": {
                    "taxonomy_version": taxonomy.version,
                    "embedding_model": embedder.model,
                },
            },
        )
    return result
