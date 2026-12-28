"""Provider-agnostic LLM client for structured JSON output."""

from __future__ import annotations

import json
import math
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from pulse.config import LLM_KEY_VARS, LLMConfig, Settings
from pulse.llm.limits import RateLimiter, RateLimitError
from pulse.process.pii import mask_pii

M = TypeVar("M", bound=BaseModel)

_SCHEMA_OVERHEAD = 150
_MIN_OUTPUT = 600


class LLMError(RuntimeError):
    pass


class ProviderError(LLMError):
    def __init__(
        self, message: str, retryable: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class LLMClient(Protocol):
    provider: str
    model: str
    tokens_used: int

    def complete_json(self, prompt: str, schema: type[M]) -> M: ...


@dataclass(frozen=True)
class Completion:
    content: str
    tokens: int | None
    truncated: bool = False


class Provider(Protocol):
    name: str

    def complete(
        self,
        prompt: str,
        schema_name: str,
        schema: dict[str, Any],
        temperature: float,
        max_output_tokens: int,
    ) -> Completion: ...


def estimate_tokens(text: str) -> int:
    """Conservative token estimate for English text."""
    return math.ceil(len(text) / 3.5) + _SCHEMA_OVERHEAD


_ALLOWED_KEYS = {"type", "properties", "required", "items", "enum", "anyOf", "$ref", "$defs"}


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema reduced to the subset accepted by strict structured output."""

    def clean(node: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key not in _ALLOWED_KEYS:
                continue
            if key in {"properties", "$defs"}:
                out[key] = {name: clean(child) for name, child in value.items()}
            elif key == "items":
                out[key] = clean(value)
            elif key == "anyOf":
                out[key] = [clean(child) for child in value]
            else:
                out[key] = value
        if "const" in node:
            out["enum"] = [node["const"]]
        if out.get("type") == "object":
            out["required"] = list(out.get("properties", {}))
            out["additionalProperties"] = False
        return out

    return clean(model.model_json_schema())


def parse_json(content: str, schema: type[M]) -> M:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    return schema.model_validate(json.loads(text))


class BaseLLMClient:
    """Adds PII masking, rate limiting, retries, and token counting to a provider."""

    def __init__(
        self,
        provider: Provider,
        config: LLMConfig,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._provider = provider
        self.provider = provider.name
        self.model = config.model
        self.config = config
        self.limiter = limiter
        self._sleep = sleep
        self.tokens_used = 0
        self.requests = 0

    def close(self) -> None:
        if self.limiter:
            self.limiter.close()
        close = getattr(self._provider, "close", None)
        if close:
            close()

    def complete_json(self, prompt: str, schema: type[M]) -> M:
        # Defense in depth: callers mask review text, and the whole prompt is masked again.
        prompt = mask_pii(prompt)
        json_schema = strict_schema(schema)
        prompt_tokens = estimate_tokens(prompt)
        output_tokens = self.config.max_output_tokens
        budget = self.config.limits.tokens_per_minute
        if prompt_tokens + output_tokens > budget:
            output_tokens = max(_MIN_OUTPUT, budget - prompt_tokens)

        last: Exception | None = None
        for attempt in range(self.config.max_attempts):
            reservation = None
            if self.limiter:
                try:
                    reservation = self.limiter.acquire(prompt_tokens + output_tokens)
                except RateLimitError as exc:
                    raise LLMError(str(exc)) from exc
            self.requests += 1
            delay = self.config.backoff_seconds * (2**attempt)
            delay += random.uniform(0, delay / 2)
            try:
                result = self._provider.complete(
                    prompt, schema.__name__, json_schema, self.config.temperature, output_tokens
                )
            except ProviderError as exc:
                # A failed request still counts; keep the input estimate as its cost.
                self._settle(reservation, prompt_tokens)
                if not exc.retryable:
                    raise
                last = exc
                if exc.retry_after is not None:
                    if exc.retry_after > 120:
                        raise LLMError(f"{exc} (retry after {exc.retry_after:.0f}s)") from exc
                    delay = max(delay, exc.retry_after)
            else:
                used = result.tokens
                if used is None:
                    used = prompt_tokens + estimate_tokens(result.content)
                self._settle(reservation, used)
                try:
                    if result.truncated:
                        raise ValueError("response was cut off at max_output_tokens")
                    return parse_json(result.content, schema)
                except (ValueError, ValidationError) as exc:
                    last = LLMError(f"invalid {schema.__name__} response: {_brief(exc)}")
                    if result.truncated:
                        output_tokens = max(
                            output_tokens, min(output_tokens * 3 // 2, budget - prompt_tokens)
                        )
                    delay = 0.0
            if attempt + 1 < self.config.max_attempts and delay > 0:
                self._sleep(delay)
        raise LLMError(f"LLM request failed after {self.config.max_attempts} attempts: {last}")

    def _settle(self, reservation: int | None, tokens: int) -> None:
        self.tokens_used += tokens
        if self.limiter and reservation is not None:
            self.limiter.settle(reservation, tokens)


def _brief(exc: Exception) -> str:
    # Never echo model output, which may quote reviews.
    if isinstance(exc, ValidationError):
        fields = ", ".join(".".join(map(str, e["loc"])) or "(root)" for e in exc.errors()[:5])
        return f"schema mismatch at {fields}"
    return str(exc)[:120]


def build_client(
    settings: Settings, on_wait: Callable[[float], None] | None = None
) -> BaseLLMClient:
    config = settings.pulse.llm
    key = settings.secrets.llm_key(config.provider)
    if key is None:
        raise LLMError(f"{LLM_KEY_VARS[config.provider]} is not set; add it to .env")
    if config.provider != "groq":
        raise LLMError(f"LLM provider {config.provider!r} is not implemented; use 'groq'")
    from pulse.llm.providers.groq import GroqProvider

    provider = GroqProvider(key.get_secret_value(), config)
    limiter = RateLimiter(
        settings.db_path, config.provider, config.model, config.limits, on_wait=on_wait
    )
    return BaseLLMClient(provider, config, limiter)
