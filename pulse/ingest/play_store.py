"""Play Store review source backed by the public listing."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from google_play_scraper import Sort
from google_play_scraper import reviews as play_reviews
from google_play_scraper.exceptions import NotFoundError
from tenacity import (
    Retrying,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from pulse.config import PlayStoreIngestConfig
from pulse.ingest.base import SourceResult, SourceStatus, mentions_name
from pulse.models import RawReview
from pulse.run import DEFAULT_TIMEZONE

PageFetcher = Callable[..., tuple[list[dict[str, Any]], Any]]


class PlayStoreSource:
    name = "play_store"

    def __init__(
        self,
        app_id: str,
        country: str = "in",
        config: PlayStoreIngestConfig | None = None,
        timezone: str = DEFAULT_TIMEZONE,
        fetcher: PageFetcher | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.app_id = app_id
        self.country = country
        self.config = config or PlayStoreIngestConfig()
        self.tz = ZoneInfo(timezone)
        self._fetcher = fetcher or play_reviews
        self._sleep = sleep

    def _page(self, token: Any) -> tuple[list[dict[str, Any]], Any]:
        retrying = Retrying(
            stop=stop_after_attempt(self.config.max_attempts),
            wait=wait_random_exponential(multiplier=self.config.backoff_seconds, max=60),
            retry=retry_if_not_exception_type(NotFoundError),
            sleep=self._sleep,
            reraise=True,
        )
        return retrying(
            self._fetcher,
            self.app_id,
            lang=self.config.lang,
            country=self.country,
            sort=Sort.NEWEST,
            count=self.config.page_size,
            continuation_token=token,
        )

    def _date(self, value: datetime | date) -> date:
        if isinstance(value, datetime):
            # google-play-scraper returns naive datetimes in the machine's local zone.
            return datetime.fromtimestamp(value.timestamp(), self.tz).date()
        return value

    def _map(self, item: dict[str, Any], day: date) -> RawReview | None:
        review_id = item.get("reviewId")
        text = item.get("content") or ""
        score = item.get("score")
        if not review_id or not text.strip() or score not in (1, 2, 3, 4, 5):
            return None
        pii_flag = mentions_name(item.get("userName"), text)
        return RawReview(
            source="play_store",
            source_review_id=str(review_id),
            rating=score,
            title=None,
            text=text,
            date=day,
            app_version=item.get("reviewCreatedVersion") or item.get("appVersion") or None,
            pii_flag=pii_flag,
        )

    def fetch(self, since: date, until: date) -> SourceResult:
        reviews: list[RawReview] = []
        skipped = 0
        token: Any = None
        earliest: date | None = None

        def result(status: SourceStatus, error: str | None = None) -> SourceResult:
            covered = min((r.date for r in reviews), default=None)
            return SourceResult(
                reviews=reviews,
                status=status,
                error=error,
                earliest_date=covered,
                skipped=skipped,
            )

        def coverage() -> str:
            covered = min((r.date for r in reviews), default=earliest)
            return f"earliest date covered is {covered.isoformat()}" if covered else "no reviews"

        for page in range(self.config.max_pages):
            if page and self.config.page_delay_seconds:
                self._sleep(self.config.page_delay_seconds)
            try:
                items, token = self._page(token)
            except Exception as exc:  # noqa: BLE001 - any fetch failure becomes a source status
                message = f"Play Store request failed ({type(exc).__name__})"
                if page == 0:
                    return result("failed", message)
                return result("partial", f"{message}; {coverage()}")

            reached_start = False
            for item in items:
                at = item.get("at")
                if not isinstance(at, date):
                    skipped += 1
                    continue
                day = self._date(at)
                earliest = day if earliest is None else min(earliest, day)
                if day < since:
                    reached_start = True
                    continue
                if day > until:
                    continue
                review = self._map(item, day)
                if review is None:
                    skipped += 1
                else:
                    reviews.append(review)
            del items

            if reached_start:
                return result("ok")
            if token is None or getattr(token, "token", token) is None:
                if page == 0 and not reviews and earliest is None:
                    return result("failed", "Play Store returned no reviews")
                return result("partial", f"Play Store listing ended early; {coverage()}")

        return result("partial", f"max-pages guard ({self.config.max_pages}) reached; {coverage()}")
