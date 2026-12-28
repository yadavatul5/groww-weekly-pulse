"""Load and validate `config/pulse.yaml`, `config/mcp.yaml`, and `.env`."""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from pulse.models import SOURCES, Source

LLMProvider = Literal["groq", "openai", "anthropic", "gemini"]
LLM_KEY_VARS: dict[str, str] = {
    "groq": "GROQ_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

MCP_TOKEN_VAR = "MCP_AUTH_TOKEN"

# Logical operation -> (required arguments, optional arguments, required results).
OPERATIONS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "append_doc": (("document", "content"), ("tab_id",), ("doc_id", "doc_url")),
    "send_email": (("to", "subject", "body"), (), ("message_id",)),
}
ALLOWED_OPERATIONS = tuple(OPERATIONS)
_SEND_PATTERN = re.compile(r"send", re.IGNORECASE)
_EXTRA_RECIPIENTS = {"cc", "bcc"}

_EMAIL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
_DOC_ID = re.compile(r"[A-Za-z0-9_-]{10,200}")
_DOC_PATH = re.compile(r"/document/(?:u/[0-9]+/)?d/([A-Za-z0-9_-]{10,200})(?:/.*)?")


def parse_document_id(document: str) -> str:
    """Return the Doc ID from a bare ID or a `https://docs.google.com/document/d/...` URL."""
    if _DOC_ID.fullmatch(document):
        return document
    parts = urlsplit(document)
    match = _DOC_PATH.fullmatch(parts.path)
    if parts.scheme == "https" and parts.netloc == "docs.google.com" and match:
        return match.group(1)
    raise ValueError("must be a Google Doc ID or a https://docs.google.com/document/d/<id> URL")


def document_url(doc_id: str) -> str:
    return f"https://docs.google.com/document/d/{doc_id}/edit"


class ConfigError(Exception):
    """Raised when configuration is missing or invalid."""


def project_root() -> Path:
    """Return the project root: `$PULSE_ROOT`, the cwd if it has `config/`, or the checkout."""
    override = os.environ.get("PULSE_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    cwd = Path.cwd()
    if (cwd / "config").is_dir():
        return cwd
    return Path(__file__).resolve().parent.parent


def db_path(root: Path) -> Path:
    return root / "data" / "pulse.db"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppConfig(_Section):
    play_store_id: str = Field(min_length=1)
    app_store_id: str | None = None
    country: str = Field(default="in", min_length=2, max_length=2)
    sources: list[Source] = Field(min_length=1)
    languages: list[str] = Field(default_factory=lambda: ["en"], min_length=1)

    @field_validator("sources", mode="before")
    @classmethod
    def _known_sources(cls, value: Any) -> Any:
        if isinstance(value, list):
            unknown = [s for s in value if s not in SOURCES]
            if unknown:
                raise ValueError(
                    f"unknown source(s) {unknown}; allowed sources are {', '.join(SOURCES)}"
                )
        return value


class WindowConfig(_Section):
    weeks: int = Field(default=12, ge=8, le=12)
    week_start: Literal["monday"] = "monday"
    timezone: str = "Asia/Kolkata"

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


class RankingWeights(_Section):
    volume: float = Field(default=0.5, ge=0, le=1)
    negativity: float = Field(default=0.3, ge=0, le=1)
    recency: float = Field(default=0.2, ge=0, le=1)

    @model_validator(mode="after")
    def _sums_to_one(self) -> RankingWeights:
        total = self.volume + self.negativity + self.recency
        if not math.isclose(total, 1.0, abs_tol=1e-6):
            raise ValueError(f"ranking weights must sum to 1.0 (got {total:g})")
        return self


class ScoringWeights(_Section):
    """Weights for combining keyword and semantic clause scores."""

    semantic_weight: float = Field(default=0.8, ge=0, le=1)
    agreement_weight: float = Field(default=0.2, ge=0, le=1)
    semantic_floor: float = Field(default=0.35, ge=-1, le=1)
    semantic_ceiling: float = Field(default=0.65, ge=-1, le=1)
    praise_weight: float = Field(default=0.5, ge=0, le=1)
    clause_bonus: float = Field(default=0.05, ge=0, le=1)
    max_clause_bonus: float = Field(default=0.15, ge=0, le=1)
    keyword_overflow: float = Field(default=0.15, ge=0, le=1)

    @model_validator(mode="after")
    def _valid_range(self) -> ScoringWeights:
        if self.semantic_ceiling <= self.semantic_floor:
            raise ValueError("semantic_ceiling must be greater than semantic_floor")
        return self


class AnalysisConfig(_Section):
    max_themes: int = Field(default=7, ge=3, le=7)
    top_themes: Literal[3] = 3
    min_confidence: float = Field(default=0.5, gt=0, le=1)
    min_theme_share: float = Field(default=0.03, ge=0, lt=1)
    taxonomy: str = Field(default="config/themes.yaml", min_length=1)
    embedding_model: str = Field(default="sentence-transformers/all-MiniLM-L6-v2", min_length=1)
    recency_days: int = Field(default=14, ge=1)
    scoring: ScoringWeights = Field(default_factory=ScoringWeights)
    ranking_weights: RankingWeights = Field(default_factory=RankingWeights)


OTHER_THEME = "other"


class ThemeDefinition(_Section):
    theme_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    label: str = Field(min_length=1)
    description: str = Field(min_length=1)
    priority: float = Field(default=1.0, gt=0, le=1)
    keywords: dict[str, float] = Field(min_length=1)
    examples: list[str] = Field(min_length=5, max_length=10)

    @field_validator("theme_id")
    @classmethod
    def _not_other(cls, value: str) -> str:
        if value == OTHER_THEME:
            raise ValueError(f"theme_id {OTHER_THEME!r} is reserved")
        return value

    @field_validator("keywords", mode="before")
    @classmethod
    def _string_keywords(cls, value: Any) -> Any:
        # YAML reads words such as `on` or `no` as booleans.
        if isinstance(value, dict):
            bad = [k for k in value if not isinstance(k, str) or not k.strip()]
            if bad:
                raise ValueError(f"keywords must be non-empty strings; quote {bad}")
        return value

    @field_validator("keywords")
    @classmethod
    def _keyword_weights(cls, value: dict[str, float]) -> dict[str, float]:
        bad = [k for k, w in value.items() if not 0 < w <= 1]
        if bad:
            raise ValueError(f"keyword weights must be in (0, 1]: {bad}")
        return value

    @field_validator("examples")
    @classmethod
    def _non_empty_examples(cls, value: list[str]) -> list[str]:
        if any(not e.strip() for e in value):
            raise ValueError("examples must be non-empty")
        return value


class Taxonomy(_Section):
    version: str = Field(min_length=1)
    themes: list[ThemeDefinition] = Field(min_length=3)
    generic_examples: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Taxonomy:
        for field in ("theme_id", "label"):
            values = [getattr(t, field) for t in self.themes]
            dupes = sorted({v for v in values if values.count(v) > 1})
            if dupes:
                raise ValueError(f"duplicate {field}: {dupes}")
        if any(not e.strip() for e in self.generic_examples):
            raise ValueError("generic_examples must be non-empty")
        return self

    def get(self, theme_id: str) -> ThemeDefinition:
        for theme in self.themes:
            if theme.theme_id == theme_id:
                return theme
        raise KeyError(theme_id)


class NoteConfig(_Section):
    max_words: int = Field(default=250, ge=1, le=250)
    quotes: Literal[3] = 3
    actions: Literal[3] = 3


class LLMLimits(_Section):
    """Provider rate limits, enforced over rolling one-minute and 24-hour windows."""

    requests_per_minute: int = Field(default=30, ge=1)
    requests_per_day: int = Field(default=1_000, ge=1)
    tokens_per_minute: int = Field(default=8_000, ge=1)
    tokens_per_day: int = Field(default=200_000, ge=1)


class LLMConfig(_Section):
    provider: LLMProvider = "groq"
    model: str = Field(min_length=1)
    temperature: float = Field(default=0.5, ge=0, le=2)
    reasoning_effort: Literal["low", "medium", "high"] | None = "low"
    max_output_tokens: int = Field(default=1_500, ge=100)
    max_attempts: int = Field(default=4, ge=1)
    backoff_seconds: float = Field(default=2.0, ge=0)
    timeout_seconds: float = Field(default=60.0, gt=0)
    limits: LLMLimits = Field(default_factory=LLMLimits)

    @model_validator(mode="after")
    def _output_fits_limits(self) -> LLMConfig:
        if self.max_output_tokens >= self.limits.tokens_per_minute:
            raise ValueError("max_output_tokens must be below limits.tokens_per_minute")
        return self


class DeliveryConfig(_Section):
    email_to: str = Field(min_length=1)
    document: str | None = None  # the running Google Doc that each week is appended to
    mode: Literal["mcp_client", "agent"] = "mcp_client"

    @field_validator("email_to")
    @classmethod
    def _one_address(cls, value: str) -> str:
        if len(value) > 254 or not _EMAIL.fullmatch(value):
            raise ValueError("must be one bare email address, such as name@example.com")
        return value

    @field_validator("document")
    @classmethod
    def _valid_document(cls, value: str | None) -> str | None:
        if value is not None:
            parse_document_id(value)
        return value

    @property
    def doc_id(self) -> str | None:
        return parse_document_id(self.document) if self.document else None

    @property
    def doc_tab_id(self) -> str | None:
        if not self.document:
            return None
        tabs = parse_qs(urlsplit(self.document).query).get("tab")
        return tabs[0] if tabs else None


class PlayStoreIngestConfig(_Section):
    lang: str = Field(default="en", min_length=2)
    page_size: int = Field(default=200, ge=1, le=4500)
    max_pages: int = Field(default=100, ge=1)
    page_delay_seconds: float = Field(default=1.0, ge=0)
    max_attempts: int = Field(default=4, ge=1)
    backoff_seconds: float = Field(default=2.0, ge=0)


class ColumnMapping(_Section):
    """Maps each `RawReview` field to the column name used in an export file."""

    source_review_id: str = "source_review_id"
    rating: str = "rating"
    title: str = "title"
    text: str = "text"
    date: str = "date"
    app_version: str = "app_version"
    language: str = "language"
    # Read only to flag reviews that mention the reviewer's own name; never stored.
    reviewer_name: str | None = None


class FileImportConfig(_Section):
    directory: str = "data/imports"
    source: Source = "file_import"
    date_format: str | None = None
    columns: ColumnMapping = Field(default_factory=ColumnMapping)


class IngestConfig(_Section):
    play_store: PlayStoreIngestConfig = Field(default_factory=PlayStoreIngestConfig)
    file_import: FileImportConfig = Field(default_factory=FileImportConfig)


class PulseConfig(_Section):
    app: AppConfig
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    window: WindowConfig = Field(default_factory=WindowConfig)
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    note: NoteConfig = Field(default_factory=NoteConfig)
    llm: LLMConfig
    delivery: DeliveryConfig


class MCPServerConfig(_Section):
    """A remote MCP server reached over Streamable HTTP with a bearer token."""

    url: str = Field(min_length=1)
    connect_timeout_seconds: float = Field(default=120.0, gt=0)
    call_timeout_seconds: float = Field(default=150.0, gt=0)

    @field_validator("url")
    @classmethod
    def _secure_url(cls, value: str) -> str:
        parts = urlsplit(value)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if not parts.hostname or not (
            parts.scheme == "https" or (parts.scheme == "http" and local)
        ):
            raise ValueError("must be an https URL (http is allowed only on localhost)")
        if parts.username or parts.password or parts.query:
            raise ValueError(f"must not contain credentials; set {MCP_TOKEN_VAR} in .env")
        return value


class MCPOperation(_Section):
    server: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    args_map: dict[str, str]  # logical argument -> tool argument
    result_map: dict[str, str]  # logical result -> tool result field


class MCPConfig(_Section):
    servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    operations: dict[str, MCPOperation] = Field(default_factory=dict)

    @field_validator("operations", mode="before")
    @classmethod
    def _allowed_operations(cls, value: Any) -> Any:
        if isinstance(value, dict):
            for name in value:
                if name not in ALLOWED_OPERATIONS:
                    raise ValueError(
                        f"unknown operation {name!r}; allowed operations are "
                        f"{', '.join(ALLOWED_OPERATIONS)}"
                    )
        return value

    @model_validator(mode="after")
    def _valid_operations(self) -> MCPConfig:
        missing = [name for name in ALLOWED_OPERATIONS if name not in self.operations]
        if missing:
            raise ValueError(f"missing operation(s): {', '.join(missing)}")
        for name, op in self.operations.items():
            if op.server not in self.servers:
                raise ValueError(f"operation {name!r} references unknown server {op.server!r}")
            if name != "send_email" and _SEND_PATTERN.search(op.tool):
                raise ValueError(
                    f"send tool {op.tool!r} is not allowed for {name!r}; "
                    "only send_email may send email"
                )
            required, optional, results = OPERATIONS[name]
            _check_map(name, "args_map", op.args_map, required, optional)
            _check_map(name, "result_map", op.result_map, results, ())
            extra = sorted(a for a in op.args_map.values() if a.lower() in _EXTRA_RECIPIENTS)
            if extra:
                raise ValueError(f"operation {name!r} may not map extra recipients {extra}")
        targets = [(op.server, op.tool) for op in self.operations.values()]
        if len(set(targets)) != len(targets):
            raise ValueError("each operation must map to a different tool")
        return self


def _check_map(
    name: str,
    field: str,
    mapping: dict[str, str],
    required: tuple[str, ...],
    optional: tuple[str, ...],
) -> None:
    missing = [key for key in required if key not in mapping]
    unknown = sorted(set(mapping) - set(required) - set(optional))
    if missing:
        raise ValueError(f"operation {name!r} {field} is missing {', '.join(missing)}")
    if unknown:
        raise ValueError(f"operation {name!r} {field} has unknown keys {', '.join(unknown)}")
    values = list(mapping.values())
    if len(set(values)) != len(values) or not all(values):
        raise ValueError(f"operation {name!r} {field} values must be unique and non-empty")


class Secrets(BaseSettings):
    """Secrets from environment variables or `.env`. Environment variables win."""

    model_config = SettingsConfigDict(env_file_encoding="utf-8", extra="ignore")

    groq_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    mcp_auth_token: SecretStr | None = None

    def llm_key(self, provider: str) -> SecretStr | None:
        key: SecretStr | None = getattr(self, f"{provider}_api_key", None)
        if key is None or not key.get_secret_value().strip():
            return None
        return key

    def mcp_token(self) -> SecretStr | None:
        token = self.mcp_auth_token
        if token is None or not token.get_secret_value().strip():
            return None
        return SecretStr(token.get_secret_value().strip())


class Settings(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    pulse: PulseConfig
    mcp: MCPConfig
    secrets: Secrets

    @property
    def db_path(self) -> Path:
        return db_path(self.root)


_M = TypeVar("_M", bound=BaseModel)


def _format_errors(path: Path, exc: ValidationError) -> str:
    lines = [f"invalid config in {path}:"]
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"]) or "(root)"
        msg = err["msg"].removeprefix("Value error, ")
        lines.append(f"  {loc}: {msg}")
    return "\n".join(lines)


def _load_yaml(path: Path, model: type[_M]) -> _M:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"invalid config in {path}: expected a YAML mapping")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_errors(path, exc)) from exc


def load_secrets(root: Path) -> Secrets:
    return Secrets(_env_file=root / ".env")


def load_taxonomy(settings: Settings) -> Taxonomy:
    return _load_yaml(settings.root / settings.pulse.analysis.taxonomy, Taxonomy)


def load_settings(root: Path | None = None) -> Settings:
    root = root or project_root()
    return Settings(
        root=root,
        pulse=_load_yaml(root / "config" / "pulse.yaml", PulseConfig),
        mcp=_load_yaml(root / "config" / "mcp.yaml", MCPConfig),
        secrets=load_secrets(root),
    )
