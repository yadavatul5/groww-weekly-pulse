"""Domain models shared across pipeline stages."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

Source = Literal["play_store", "app_store", "file_import"]
SOURCES: tuple[str, ...] = get_args(Source)

Rating = Annotated[int, Field(ge=1, le=5)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RawReview(_Model):
    """A review as it leaves an ingestion adapter, with reviewer identity removed."""

    source: Source
    source_review_id: str = Field(min_length=1)
    rating: Rating | None = None
    title: str | None = None
    text: str
    date: date
    app_version: str | None = None
    language: str | None = None
    pii_flag: bool = False


class Review(_Model):
    """A processed review as stored in the `reviews` table."""

    review_key: str = Field(min_length=1)
    source: Source
    rating: Rating | None = None
    title: str | None = None
    text: str
    review_date: date
    app_version: str | None = None
    language: str | None = None
    word_count: int = Field(default=0, ge=0)
    pii_flag: bool = False
    low_content: bool = False
    ingested_at: datetime


class Theme(_Model):
    """A theme kept for one run."""

    run_id: str
    theme_id: str
    label: str
    description: str = ""
    review_count: int = Field(default=0, ge=0)
    avg_rating: float | None = None
    volume_share: float | None = Field(default=None, ge=0, le=1)
    neg_share: float | None = Field(default=None, ge=0, le=1)
    recency: float | None = Field(default=None, ge=0, le=1)
    share_delta: float | None = None  # change in volume_share since the previous run
    score: float | None = None
    rank: int | None = Field(default=None, ge=1)


class ReviewTheme(_Model):
    """Assignment of one review to a theme (or `other`) for a run."""

    run_id: str
    review_key: str
    theme_id: str
    confidence: float = Field(ge=0, le=1)


class ThemeLine(_Model):
    label: str
    share_pct: int = Field(ge=0, le=100)
    trend: Literal["up", "down", "flat"] | None = None
    one_liner: str


class Quote(_Model):
    text: str
    source: Literal["Play Store", "App Store"]
    rating: Rating
    review_key: str  # used for verification only; never rendered


class Action(_Model):
    title: str
    detail: str
    theme_label: str


class PulseNote(_Model):
    week_label: str
    period: str
    themes: list[ThemeLine] = Field(min_length=3, max_length=3)
    quotes: list[Quote] = Field(min_length=3, max_length=3)
    actions: list[Action] = Field(min_length=3, max_length=3)
