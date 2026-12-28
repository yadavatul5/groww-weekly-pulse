from __future__ import annotations

import json
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from google_play_scraper import Sort
from typer.testing import CliRunner

from pulse.cli import app
from pulse.config import ColumnMapping, FileImportConfig, PlayStoreIngestConfig, load_settings
from pulse.ingest import pipeline
from pulse.ingest.base import SourceResult, mentions_name
from pulse.ingest.file_import import FileImportSource
from pulse.ingest.play_store import PlayStoreSource
from pulse.models import RawReview
from pulse.run import Window
from pulse.store.db import session
from pulse.store.reviews import load_reviews

FIXTURES = Path(__file__).parent / "fixtures"
UNTIL = date(2026, 12, 27)
SINCE = UNTIL - timedelta(weeks=12)
SPAN = Window(SINCE, UNTIL)
FAST = PlayStoreIngestConfig(page_size=2, max_pages=5, page_delay_seconds=0.5, backoff_seconds=0)


def item(i: int, day: date, text: str | None = None, name: str = "Zorblax Quenby") -> dict:
    return {
        "reviewId": f"gp:{i}",
        "userName": name,
        "userImage": "https://example.invalid/avatar.png",
        "content": text or f"Review number {i} says the order screen froze during market open",
        "score": 2,
        "thumbsUpCount": 3,
        "reviewCreatedVersion": "17.2.0",
        "at": datetime(day.year, day.month, day.day, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata")),
        "replyContent": "Thanks from the support team",
        "repliedAt": None,
        "appVersion": "17.2.0",
    }


class FakePlay:
    def __init__(self, pages: list[list[dict]], fail_times: int = 0, fail_on: int | None = None):
        self.pages = pages
        self.calls: list[dict] = []
        self.fail_times = fail_times
        self.fail_on = fail_on

    def __call__(self, app_id: str, **kwargs):
        self.calls.append({"app_id": app_id, **kwargs})
        token = kwargs["continuation_token"]
        index = 0 if token is None else int(token.token)
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError("boom")
        if self.fail_on == index:
            raise ConnectionError("boom")
        nxt = str(index + 1) if index + 1 < len(self.pages) else None
        return self.pages[index], SimpleNamespace(token=nxt)


def source(fake: FakePlay, config: PlayStoreIngestConfig = FAST, sleeps: list | None = None):
    sleeps = [] if sleeps is None else sleeps
    return PlayStoreSource("com.nextbillion.groww", "in", config, fetcher=fake, sleep=sleeps.append)


def test_play_store_paginates_until_window_start() -> None:
    fake = FakePlay(
        [
            [item(1, UNTIL + timedelta(days=1)), item(2, UNTIL)],
            [item(3, SINCE), item(4, SINCE - timedelta(days=1))],
            [item(5, SINCE - timedelta(days=2))],
        ]
    )
    sleeps: list[float] = []
    result = source(fake, sleeps=sleeps).fetch(SINCE, UNTIL)
    assert result.status == "ok"
    assert [r.source_review_id for r in result.reviews] == ["gp:2", "gp:3"]
    assert len(fake.calls) == 2
    first = fake.calls[0]
    assert (first["lang"], first["country"], first["sort"]) == ("en", "in", Sort.NEWEST)
    assert fake.calls[1]["continuation_token"].token == "1"
    assert sleeps == [0.5]


def test_max_pages_guard_marks_partial() -> None:
    pages = [[item(i, UNTIL - timedelta(days=i))] for i in range(10)]
    result = source(FakePlay(pages)).fetch(SINCE, UNTIL)
    assert result.status == "partial"
    assert result.earliest_date == UNTIL - timedelta(days=4)
    assert "max-pages" in result.error and result.earliest_date.isoformat() in result.error


def test_retries_transient_failures() -> None:
    fake = FakePlay([[item(1, UNTIL), item(2, SINCE - timedelta(days=1))]], fail_times=2)
    assert source(fake).fetch(SINCE, UNTIL).status == "ok"
    assert len(fake.calls) == 3


def test_failures_report_status() -> None:
    assert source(FakePlay([], fail_on=0)).fetch(SINCE, UNTIL).status == "failed"
    pages = [[item(1, UNTIL)], [item(2, UNTIL)]]
    result = source(FakePlay(pages, fail_on=1)).fetch(SINCE, UNTIL)
    assert result.status == "partial" and len(result.reviews) == 1


def test_listing_ending_early_is_partial() -> None:
    assert source(FakePlay([[item(1, UNTIL)]])).fetch(SINCE, UNTIL).status == "partial"


def test_identity_is_dropped_before_storage(project: Path) -> None:
    settings = load_settings(project)
    fake = FakePlay([[item(1, UNTIL), item(2, SINCE - timedelta(days=1))]])
    pipeline.ingest(settings, SPAN, [source(fake)])
    blob = settings.db_path.read_bytes()
    for secret in (b"Zorblax", b"Quenby", b"avatar.png", b"support team", b"gp:1"):
        assert secret not in blob
    with session(settings.db_path) as conn:
        (stored,) = load_reviews(conn)
    assert stored.app_version == "17.2.0" and not stored.pii_flag


def test_reviewer_name_in_text_is_flagged() -> None:
    text = "I am Zorblax Quenby and my KYC is still pending after a week"
    fake = FakePlay([[item(1, UNTIL, text), item(2, SINCE - timedelta(days=1))]])
    (review,) = source(fake).fetch(SINCE, UNTIL).reviews
    assert review.pii_flag


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("Zorblax Quenby", "regards, zorblax", True),
        ("Zorblax Quenby", "Zorblaxian app", False),
        ("A Google user", "a google user cannot log in", False),
        ("Good Trader", "good app for a trader", False),
        (None, "anything", False),
    ],
)
def test_mentions_name(name: str | None, text: str, expected: bool) -> None:
    assert mentions_name(name, text) is expected


MAPPING = ColumnMapping(
    source_review_id="Review ID",
    rating="Star Rating",
    title="Review Title",
    text="Review Text",
    date="Review Submit Date",
    app_version="App Version Name",
)


def test_file_import_csv_mapping(tmp_path: Path) -> None:
    imports = tmp_path / "data" / "imports"
    imports.mkdir(parents=True)
    shutil.copy(FIXTURES / "import_sample.csv", imports)
    result = FileImportSource(tmp_path, FileImportConfig(columns=MAPPING)).fetch(SINCE, UNTIL)
    assert result.status == "ok" and result.skipped == 1
    first, second = result.reviews
    assert first == RawReview(
        source="file_import",
        source_review_id="r1",
        rating=2,
        title="Slow withdrawal",
        text="My withdrawal has been stuck for four days now",
        date=date(2026, 12, 20),
        app_version="17.2.0",
    )
    assert second.title is None and second.rating == 5


def test_file_import_json_and_errors(tmp_path: Path) -> None:
    imports = tmp_path / "data" / "imports"
    assert FileImportSource(tmp_path).fetch(SINCE, UNTIL).status == "failed"
    imports.mkdir(parents=True)
    rows = [{"rating": 4, "text": "Zorblax here, charts are nice", "date": "2026-12-20T10:00:00Z",
             "userName": "Zorblax"}]  # fmt: skip
    (imports / "a.json").write_text(json.dumps({"reviews": rows}))
    (imports / "b.json").write_text("{broken")
    result = FileImportSource(tmp_path).fetch(SINCE, UNTIL)
    assert result.status == "partial" and "b.json" in result.error
    (review,) = result.reviews
    assert review.pii_flag and len(review.source_review_id) == 64


def test_file_import_wrong_mapping(tmp_path: Path) -> None:
    imports = tmp_path / "data" / "imports"
    imports.mkdir(parents=True)
    shutil.copy(FIXTURES / "import_sample.csv", imports)
    result = FileImportSource(tmp_path).fetch(SINCE, UNTIL)
    assert result.status == "failed" and "missing mapped column" in result.error


class StaticSource:
    name = "play_store"

    def __init__(self, reviews: list[RawReview], status: str = "ok") -> None:
        self.reviews = reviews
        self.status = status

    def fetch(self, since: date, until: date) -> SourceResult:
        self.seen = (since, until)
        return SourceResult(reviews=list(self.reviews), status=self.status)


def reviews_fixture() -> list[RawReview]:
    return [
        RawReview(source="play_store", source_review_id=str(i), rating=3,
                  text=f"Order {i} was rejected while the market was moving quickly",
                  date=UNTIL - timedelta(days=i))
        for i in range(5)
    ]  # fmt: skip


def dump(path: Path) -> list[tuple]:
    with session(path) as conn:
        return [tuple(r) for r in conn.execute("SELECT * FROM reviews ORDER BY review_key")]


def test_reingest_is_idempotent(project: Path) -> None:
    settings = load_settings(project)
    src = StaticSource(reviews_fixture())
    assert pipeline.ingest(settings, SPAN, [src]).stored.inserted == 5
    before = dump(settings.db_path)
    again = pipeline.ingest(settings, SPAN, [src])
    assert again.stored.inserted == 0 and again.stored.unchanged == 5
    assert dump(settings.db_path) == before


def test_upsert_updates_edited_review(project: Path) -> None:
    settings = load_settings(project)
    (review, *_) = reviews_fixture()
    pipeline.ingest(settings, SPAN, [StaticSource([review])])
    edited = review.model_copy(update={"rating": 1})
    assert pipeline.ingest(settings, SPAN, [StaticSource([edited])]).stored.updated == 1
    with session(settings.db_path) as conn:
        (stored,) = load_reviews(conn)
    assert stored.rating == 1


def test_cli_ingest(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = StaticSource(reviews_fixture())
    monkeypatch.setattr(pipeline, "build_sources", lambda settings: [src])
    runner = CliRunner()
    args = ["ingest", "--since", "2026-12-01", "--until", "2026-12-27"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert src.seen == (date(2026, 12, 1), UNTIL)
    for label in (
        "Source play_store: ok",
        "fetched",
        "deduped",
        "PII-flagged",
        "too short",
        "not English",
        "in window",
    ):
        assert label in result.output
    assert runner.invoke(app, args).exit_code == 0
    assert len(dump(load_settings(project).db_path)) == 5


def test_cli_ingest_failure_and_bad_dates(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "build_sources", lambda settings: [StaticSource([], "failed")])
    runner = CliRunner()
    assert runner.invoke(app, ["ingest"]).exit_code == 1
    assert runner.invoke(app, ["ingest", "--since", "yesterday"]).exit_code == 2
    bad = ["ingest", "--since", "2026-12-27", "--until", "2026-12-01"]
    assert runner.invoke(app, bad).exit_code == 2


def test_build_sources(project: Path) -> None:
    settings = load_settings(project)
    assert [s.name for s in pipeline.build_sources(settings)] == ["play_store"]
    settings.pulse.app.sources = ["file_import"]
    assert [s.name for s in pipeline.build_sources(settings)] == ["file_import"]


def test_ingest_removes_stale_filtered_reviews(project: Path) -> None:
    settings = load_settings(project)
    with session(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO reviews (review_key, source, rating, text, review_date, word_count,"
            " ingested_at)"
            " VALUES ('old', 'play_store', 5, 'good', '2026-12-20', 1, '2026-12-20T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO reviews (review_key, source, rating, text, review_date, language,"
            " word_count, ingested_at) VALUES ('emoji', 'play_store', 4,"
            " 'The charts load quickly and the layout is clean 👍', '2026-12-20', 'en', 9,"
            " '2026-12-20T00:00:00+00:00')"
        )
    report = pipeline.ingest(settings, SPAN, [StaticSource(reviews_fixture())])
    assert report.removed == 1
    with session(settings.db_path) as conn:
        stored = {r.review_key: r for r in load_reviews(conn)}
    assert "old" not in stored
    assert stored["emoji"].text == "The charts load quickly and the layout is clean"
