"""Run ingestion for every configured source and store the results."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from pulse.config import Settings
from pulse.ingest.base import ReviewSource, SourceResult
from pulse.ingest.file_import import FileImportSource
from pulse.ingest.play_store import PlayStoreSource
from pulse.models import Review
from pulse.process.dedupe import dedupe
from pulse.process.language import detect_language, is_too_short, keep_language, word_count
from pulse.process.normalize import normalize_text
from pulse.process.pipeline import ProcessResult, process_reviews
from pulse.run import Window
from pulse.store.db import session
from pulse.store.reviews import UpsertStats, delete_reviews, load_reviews, upsert_reviews


@dataclass
class IngestReport:
    window: Window
    sources: dict[str, SourceResult] = field(default_factory=dict)
    processed: ProcessResult = field(default_factory=ProcessResult)
    stored: UpsertStats = field(default_factory=UpsertStats)
    removed: int = 0

    @property
    def fetched(self) -> int:
        return sum(len(r.reviews) for r in self.sources.values())

    @property
    def failed(self) -> bool:
        return all(r.status == "failed" for r in self.sources.values())


def build_sources(settings: Settings) -> list[ReviewSource]:
    cfg = settings.pulse
    tz = cfg.window.timezone
    sources: list[ReviewSource] = []
    for name in cfg.app.sources:
        if name == "play_store":
            sources.append(
                PlayStoreSource(cfg.app.play_store_id, cfg.app.country, cfg.ingest.play_store, tz)
            )
        elif name == "file_import":
            sources.append(FileImportSource(settings.root, cfg.ingest.file_import, tz))
        else:
            raise ValueError(f"source {name!r} is not available in version 1")
    return sources


def ingest(
    settings: Settings, span: Window, sources: Sequence[ReviewSource] | None = None
) -> IngestReport:
    report = IngestReport(window=span)
    for source in sources if sources is not None else build_sources(settings):
        report.sources[source.name] = source.fetch(span.start, span.end)
    if report.failed:
        return report

    raws = [review for result in report.sources.values() for review in result.reviews]
    report.processed = process_reviews(raws, span, settings.pulse.app.languages)
    languages = settings.pulse.app.languages
    with session(settings.db_path) as conn:
        stale = set(report.processed.discarded)
        refreshed: list[Review] = []
        for review in load_reviews(conn, span.start, span.end):
            text = normalize_text(review.text)
            if is_too_short(text):
                stale.add(review.review_key)
                continue
            language = detect_language(text)
            if not keep_language(language, languages):
                stale.add(review.review_key)
                continue
            title = normalize_text(review.title) or None
            if (text, title, language) != (review.text, review.title, review.language):
                refreshed.append(
                    review.model_copy(
                        update={
                            "text": text,
                            "title": title,
                            "language": language,
                            "word_count": word_count(text),
                            "low_content": False,
                        }
                    )
                )
        report.removed = delete_reviews(conn, stale)
        if refreshed:
            report.removed += delete_reviews(conn, (r.review_key for r in refreshed))
            kept, _ = dedupe(refreshed)
            report.removed -= upsert_reviews(conn, kept).inserted
        report.stored = upsert_reviews(conn, report.processed.reviews)
    return report
