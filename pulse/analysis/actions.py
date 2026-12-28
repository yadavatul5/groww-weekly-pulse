"""Action ideas grounded in the top themes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from pulse.analysis.quotes import (
    ThemedReview,
    best_excerpt,
    recurring_keywords,
    recurring_terms,
    score_candidate,
    theme_matcher,
)
from pulse.analysis.topics import Topic, topics_for
from pulse.config import Taxonomy
from pulse.llm.client import LLMClient
from pulse.models import Quote, Theme
from pulse.process.pii import detect_pii, mask_pii
from pulse.prompts import render_prompt

EXCERPTS_PER_THEME = 6
EXCERPT_WORDS = 32
Owner = Literal["Product", "Support", "Eng", "Growth"]


class ActionIdea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    detail: str
    theme_id: str
    owner_hint: Owner


class ActionIdeas(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actions: list[ActionIdea]


@dataclass
class Excerpt:
    rating: int | None
    text: str  # masked copy for the LLM


@dataclass
class ThemeSummary:
    theme: Theme
    share_pct: int
    neg_pct: int
    delta: str
    terms: list[str]
    excerpts: list[Excerpt]
    focus: Topic | None = None

    @property
    def theme_id(self) -> str:
        return self.theme.theme_id


def pct(share: float | None) -> int:
    return int(round((share or 0.0) * 100))


def llm_safe(member: ThemedReview) -> bool:
    """Flagged reviews without a detectable span may hold a reviewer's name."""
    review = member.review
    return not review.pii_flag or detect_pii(review.text).pii_flag


def _excerpts(
    theme: Theme,
    members: Sequence[ThemedReview],
    taxonomy: Taxonomy,
    window_end: date,
    focus: Topic | None = None,
) -> list[Excerpt]:
    matcher = theme_matcher(taxonomy, theme.theme_id)
    recurring = recurring_keywords(members, matcher)
    pool = [m for m in members if llm_safe(m)]
    mostly_negative = (theme.neg_share or 0.0) >= 0.4

    def order(m: ThemedReview) -> tuple[int, float, str]:
        rating = m.review.rating or 3
        tier = 0 if rating <= 2 or m.mixed else 1
        score = score_candidate(m, theme, window_end, recurring)
        if mostly_negative and rating <= 2:
            score += 0.1
        return tier, -score, m.review.review_key

    ranked = sorted(pool, key=order)

    chosen: list[ThemedReview] = []
    taken: set[str] = set()

    def take(m: ThemedReview) -> None:
        chosen.append(m)
        taken.add(m.review.review_key)

    if focus is not None:
        # Show the focus topic repeatedly so the model sees what users share.
        for m in ranked:
            if len(chosen) >= EXCERPTS_PER_THEME:
                break
            if order(m)[0] == 0 and focus.in_review(m):
                take(m)
    else:
        # Spread picks across the theme's recurring topics, most common first.
        for keyword, _ in sorted(recurring.items(), key=lambda kv: (-kv[1], kv[0])):
            if len(chosen) >= EXCERPTS_PER_THEME - 2:
                break
            for m in ranked:
                if m.review.review_key not in taken and keyword in m.keywords and order(m)[0] == 0:
                    take(m)
                    break
    for m in ranked:
        if len(chosen) >= EXCERPTS_PER_THEME:
            break
        if m.review.review_key not in taken:
            take(m)

    excerpts = []
    for m in chosen:
        text = mask_pii(m.review.text)
        cutter = focus.matcher if focus is not None and focus.in_review(m) else matcher
        start, end = best_excerpt(text, cutter, EXCERPT_WORDS)
        excerpts.append(Excerpt(m.review.rating, mask_pii(text[start:end])))
    return excerpts


def summarize_themes(
    themes: Sequence[Theme],
    members: dict[str, list[ThemedReview]],
    taxonomy: Taxonomy,
    window_end: date,
) -> list[ThemeSummary]:
    summaries = []
    for theme in themes:
        delta = theme.share_delta
        topics = topics_for(theme.theme_id, members[theme.theme_id])
        focus = topics[0] if topics else None
        terms = [t.label for t in topics[:4]] or recurring_terms(
            members[theme.theme_id], theme_matcher(taxonomy, theme.theme_id)
        )
        summaries.append(
            ThemeSummary(
                theme=theme,
                share_pct=pct(theme.volume_share),
                neg_pct=pct(theme.neg_share),
                delta="no previous week" if delta is None else f"{delta * 100:+.1f} points",
                terms=terms,
                excerpts=_excerpts(theme, members[theme.theme_id], taxonomy, window_end, focus),
                focus=focus,
            )
        )
    return summaries


def quote_texts(quotes: Mapping[str, Quote] | None) -> dict[str, str]:
    return {theme_id: mask_pii(q.text) for theme_id, q in (quotes or {}).items()}


def generate_actions(
    llm: LLMClient,
    summaries: Sequence[ThemeSummary],
    feedback: str = "",
    quotes: Mapping[str, Quote] | None = None,
) -> list[ActionIdea]:
    prompt = render_prompt(
        "actions", themes=summaries, quotes=quote_texts(quotes), feedback=mask_pii(feedback)
    )
    return llm.complete_json(prompt, ActionIdeas).actions
