from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from pulse.analysis.quotes import QuotePicks
from pulse.config import LLMConfig, LLMLimits, load_settings
from pulse.llm.client import BaseLLMClient, LLMError, build_client, strict_schema
from pulse.llm.limits import RateLimiter, RateLimitError
from pulse.llm.providers.groq import GROQ_URL, GroqProvider, parse_duration


class Reply(BaseModel):
    answer: str


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def ok(content: str = '{"answer": "yes"}', tokens: int = 500, finish: str = "stop"):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"total_tokens": tokens},
        },
    )


def make_client(responses: list[httpx.Response], limiter: RateLimiter | None = None, **cfg):
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return queue.pop(0)

    config = LLMConfig(model="openai/gpt-oss-120b", backoff_seconds=0, **cfg)
    provider = GroqProvider("secret", config, transport=httpx.MockTransport(handler))
    client = BaseLLMClient(provider, config, limiter, sleep=lambda s: None)
    return client, requests


def limiter(tmp_path: Path, clock: Clock, **limits) -> RateLimiter:
    return RateLimiter(
        tmp_path / "db.sqlite", "groq", "m", LLMLimits(**limits), clock=clock, sleep=clock.sleep
    )


def test_default_config_uses_groq_and_limits(project: Path) -> None:
    llm = load_settings(project).pulse.llm
    assert (llm.provider, llm.model) == ("groq", "openai/gpt-oss-120b")
    assert llm.limits == LLMLimits(
        requests_per_minute=30,
        requests_per_day=1000,
        tokens_per_minute=8000,
        tokens_per_day=200_000,
    )


def test_groq_request_and_token_count() -> None:
    client, requests = make_client([ok()])
    assert client.complete_json("hello", Reply).answer == "yes"
    body = json.loads(requests[0].content)
    assert str(requests[0].url) == GROQ_URL
    assert requests[0].headers["authorization"] == "Bearer secret"
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["temperature"] == 0.5
    assert body["reasoning_effort"] == "low"
    assert body["include_reasoning"] is False
    assert body["response_format"]["json_schema"]["strict"] is True
    assert client.tokens_used == 500


def test_strict_schema_closes_objects() -> None:
    schema = strict_schema(QuotePicks)
    assert schema["additionalProperties"] is False
    pick = schema["$defs"]["QuotePick"]
    assert pick["required"] == ["candidate_id", "start", "end"]
    assert pick["additionalProperties"] is False


def test_prompt_is_masked_before_sending() -> None:
    client, requests = make_client([ok()])
    client.complete_json("call 9876543210 now", Reply)
    content = json.loads(requests[0].content)["messages"][0]["content"]
    assert content == "call [redacted] now"


def test_retries_server_errors_and_bad_json() -> None:
    client, requests = make_client(
        [httpx.Response(503, json={}), ok("not json"), ok("{", finish="length"), ok()]
    )
    assert client.complete_json("hello", Reply).answer == "yes"
    assert len(requests) == 4


def test_gives_up_after_max_attempts() -> None:
    client, requests = make_client([ok("nope"), ok("nope")], max_attempts=2)
    with pytest.raises(LLMError, match="after 2 attempts"):
        client.complete_json("hello", Reply)
    assert len(requests) == 2


def test_invalid_key_is_not_retried() -> None:
    client, requests = make_client([httpx.Response(401, json={"error": {"message": "bad"}})])
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        client.complete_json("hello", Reply)
    assert len(requests) == 1


def test_rate_limit_response_honours_retry_after() -> None:
    limited = httpx.Response(429, headers={"retry-after": "7"}, json={"error": {"message": "x"}})
    client, _ = make_client([limited, ok()])
    waits: list[float] = []
    client._sleep = waits.append
    client.complete_json("hello", Reply)
    assert waits == [7.0]


def test_daily_rate_limit_response_fails_fast() -> None:
    limited = httpx.Response(429, json={"error": {"message": "tokens per day (TPD)"}})
    client, requests = make_client([limited])
    with pytest.raises(LLMError, match="rate limit"):
        client.complete_json("hello", Reply)
    assert len(requests) == 1


def test_requests_per_minute_waits(tmp_path: Path) -> None:
    clock = Clock()
    lim = limiter(tmp_path, clock, requests_per_minute=2)
    lim.acquire(10)
    lim.acquire(10)
    lim.acquire(10)
    assert len(clock.slept) == 1 and clock.slept[0] >= 60


def test_tokens_per_minute_waits(tmp_path: Path) -> None:
    clock = Clock()
    lim = limiter(tmp_path, clock)
    lim.acquire(5000)
    clock.now += 20
    lim.acquire(4000)
    assert clock.slept[0] == pytest.approx(40.05)
    assert lim.usage().tokens_minute == 4000


def test_daily_limits_fail_and_persist(tmp_path: Path) -> None:
    clock = Clock()
    lim = limiter(tmp_path, clock, requests_per_day=2)
    lim.acquire(10)
    lim.acquire(10)
    lim.close()
    again = limiter(tmp_path, clock, requests_per_day=2)
    with pytest.raises(RateLimitError, match="daily"):
        again.acquire(10)
    clock.now += 86_401
    again.acquire(10)

    tokens = limiter(tmp_path, clock, tokens_per_day=100)
    with pytest.raises(RateLimitError, match="tokens used"):
        tokens.acquire(95)


def test_oversized_request_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(RateLimitError, match="tokens-per-minute"):
        limiter(tmp_path, Clock()).acquire(9000)


def test_client_records_actual_usage(tmp_path: Path) -> None:
    lim = limiter(tmp_path, Clock())
    client, _ = make_client([ok(tokens=321)], lim)
    client.complete_json("hello", Reply)
    assert lim.usage().tokens_day == 321


def test_client_reports_exhausted_daily_limit(tmp_path: Path) -> None:
    lim = limiter(tmp_path, Clock(), requests_per_day=1)
    client, _ = make_client([ok()], lim)
    client.complete_json("hello", Reply)
    with pytest.raises(LLMError, match="daily LLM limit"):
        client.complete_json("hello", Reply)


def test_build_client_requires_key(project: Path) -> None:
    client = build_client(load_settings(project))
    assert client.provider == "groq"
    client.close()
    (project / ".env").unlink()
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        build_client(load_settings(project))


def test_parse_duration() -> None:
    assert parse_duration("2m59.5s") == pytest.approx(179.5)
    assert parse_duration("3") == 3.0
    assert parse_duration(None) is None
