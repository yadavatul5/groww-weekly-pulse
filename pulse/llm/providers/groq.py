"""Groq chat completions provider."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from pulse.config import LLMConfig
from pulse.llm.client import Completion, ProviderError

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
_STRICT_MODELS = {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration(value: str | None) -> float | None:
    """Parse Groq reset values such as `7.66s` or `2m59.56s`."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    parts = _DURATION.findall(value)
    return sum(float(n) * _UNITS[u] for n, u in parts) if parts else None


def _int(value: str | None) -> int | None:
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


class GroqProvider:
    name = "groq"

    def __init__(
        self,
        api_key: str,
        config: LLMConfig,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=config.timeout_seconds,
            transport=transport,
        )
        self._sleep = sleep
        self._clock = clock
        self._remaining_tokens: int | None = None
        self._tokens_reset_at = 0.0
        self._remaining_requests: int | None = None

    def close(self) -> None:
        self._http.close()

    def _payload(
        self,
        prompt: str,
        schema_name: str,
        schema: dict[str, Any],
        temperature: float,
        max_output_tokens: int,
    ) -> dict[str, Any]:
        model = self.config.model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_completion_tokens": max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": model in _STRICT_MODELS,
                    "schema": schema,
                },
            },
        }
        if "gpt-oss" in model:
            payload["include_reasoning"] = False
            if self.config.reasoning_effort:
                payload["reasoning_effort"] = self.config.reasoning_effort
        return payload

    def _respect_server_limits(self, needed: int) -> None:
        if self._remaining_requests is not None and self._remaining_requests <= 0:
            raise ProviderError("Groq reports no requests left for today")
        if self._remaining_tokens is not None and self._remaining_tokens < needed:
            wait = self._tokens_reset_at - self._clock()
            if wait > 0:
                self._sleep(min(wait, 60.0))
            self._remaining_tokens = None

    def _record_limits(self, headers: httpx.Headers) -> None:
        requests = _int(headers.get("x-ratelimit-remaining-requests"))
        if requests is not None:
            self._remaining_requests = requests
        tokens = _int(headers.get("x-ratelimit-remaining-tokens"))
        reset = parse_duration(headers.get("x-ratelimit-reset-tokens"))
        if tokens is not None and reset is not None:
            self._remaining_tokens = tokens
            self._tokens_reset_at = self._clock() + reset

    def complete(
        self,
        prompt: str,
        schema_name: str,
        schema: dict[str, Any],
        temperature: float,
        max_output_tokens: int,
    ) -> Completion:
        self._respect_server_limits(len(prompt) // 4 + max_output_tokens)
        payload = self._payload(prompt, schema_name, schema, temperature, max_output_tokens)
        try:
            response = self._http.post(GROQ_URL, json=payload)
        except httpx.TransportError as exc:
            raise ProviderError(f"cannot reach Groq: {type(exc).__name__}", retryable=True) from exc

        self._record_limits(response.headers)
        if response.status_code != 200:
            raise self._error(response)
        try:
            body = response.json()
            choice = body["choices"][0]
            content = choice["message"].get("content") or ""
            usage = body.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderError("unexpected response from Groq", retryable=True) from exc
        return Completion(
            content=content,
            tokens=usage.get("total_tokens"),
            truncated=choice.get("finish_reason") == "length",
        )

    @staticmethod
    def _error(response: httpx.Response) -> ProviderError:
        status = response.status_code
        try:
            error = response.json().get("error") or {}
            message = str(error.get("message") or "")[:300]
            code = str(error.get("code") or "")
        except (ValueError, AttributeError):
            message, code = "", ""
        if status in (401, 403):
            return ProviderError(f"Groq rejected the API key ({status}); check GROQ_API_KEY")
        if status == 429:
            retry_after = parse_duration(response.headers.get("retry-after"))
            daily = "per day" in message.lower() or "(rpd)" in message.lower()
            daily = daily or "(tpd)" in message.lower()
            return ProviderError(
                f"Groq rate limit: {message}", retryable=not daily, retry_after=retry_after
            )
        if status == 413:
            return ProviderError(f"request is too large for Groq's limits: {message}")
        retryable = status >= 500 or status in (408, 498) or code == "json_validate_failed"
        return ProviderError(f"Groq error {status}: {message or code}", retryable=retryable)
