"""CSV/JSON review importer for manual exports."""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pulse.config import FileImportConfig
from pulse.ingest.base import SourceResult, mentions_name
from pulse.models import RawReview
from pulse.run import DEFAULT_TIMEZONE

_NAME_COLUMNS = ("userName", "user_name", "username", "author", "reviewer", "name")


class ImportFileError(ValueError):
    pass


def _read_rows(path: Path) -> Iterator[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as fh:
            yield from csv.DictReader(fh)
        return
    content = path.read_text(encoding="utf-8-sig")
    if suffix == ".jsonl":
        data: Any = [json.loads(line) for line in content.splitlines() if line.strip()]
    else:
        data = json.loads(content)
        if isinstance(data, dict):
            data = data.get("reviews")
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ImportFileError("expected a list of review objects")
    yield from data


def _text(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


class FileImportSource:
    name = "file_import"

    def __init__(
        self,
        root: Path,
        config: FileImportConfig | None = None,
        timezone: str = DEFAULT_TIMEZONE,
    ) -> None:
        self.config = config or FileImportConfig()
        directory = Path(self.config.directory)
        self.directory = directory if directory.is_absolute() else root / directory
        self.tz = ZoneInfo(timezone)

    def _date(self, value: Any) -> date:
        raw = _text(value)
        if raw is None:
            raise ValueError("missing date")
        if self.config.date_format:
            parsed = datetime.strptime(raw, self.config.date_format)
        else:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(self.tz)
        return parsed.date()

    def _map(self, row: dict[str, Any], day: date) -> RawReview | None:
        cols = self.config.columns
        text = _text(row.get(cols.text))
        if text is None:
            return None
        try:
            rating = int(float(_text(row.get(cols.rating)) or ""))
        except ValueError:
            return None
        if not 1 <= rating <= 5:
            return None
        title = _text(row.get(cols.title))
        review_id = _text(row.get(cols.source_review_id))
        if review_id is None:
            basis = f"{day.isoformat()}|{rating}|{title or ''}|{text}"
            review_id = hashlib.sha256(basis.encode()).hexdigest()

        name_columns = (cols.reviewer_name,) if cols.reviewer_name else _NAME_COLUMNS
        pii_flag = any(mentions_name(_text(row.get(c)), text, title) for c in name_columns)

        return RawReview(
            source=self.config.source,
            source_review_id=review_id,
            rating=rating,
            title=title,
            text=text,
            date=day,
            app_version=_text(row.get(cols.app_version)),
            language=_text(row.get(cols.language)),
            pii_flag=pii_flag,
        )

    def fetch(self, since: date, until: date) -> SourceResult:
        files = (
            sorted(
                p
                for p in self.directory.iterdir()
                if p.is_file() and p.suffix.lower() in {".csv", ".json", ".jsonl"}
            )
            if self.directory.is_dir()
            else []
        )
        if not files:
            return SourceResult(
                status="failed", error=f"no CSV or JSON exports found in {self.directory}"
            )

        reviews: list[RawReview] = []
        skipped = 0
        errors: list[str] = []
        for path in files:
            try:
                rows = list(_read_rows(path))
            except (OSError, ValueError, csv.Error) as exc:
                errors.append(f"{path.name}: cannot parse ({type(exc).__name__})")
                continue
            cols = self.config.columns
            if rows and (cols.text not in rows[0] or cols.date not in rows[0]):
                errors.append(f"{path.name}: missing mapped column {cols.text!r} or {cols.date!r}")
                continue
            for row in rows:
                try:
                    day = self._date(row.get(cols.date))
                except ValueError:
                    skipped += 1
                    continue
                if not since <= day <= until:
                    continue
                review = self._map(row, day)
                if review is None:
                    skipped += 1
                else:
                    reviews.append(review)

        if errors and len(errors) == len(files):
            return SourceResult(status="failed", error="; ".join(errors), skipped=skipped)
        if errors:
            return SourceResult(
                reviews=reviews, status="partial", error="; ".join(errors), skipped=skipped
            )
        return SourceResult(reviews=reviews, skipped=skipped)
