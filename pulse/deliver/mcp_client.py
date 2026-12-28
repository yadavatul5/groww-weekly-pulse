"""Streamable HTTP sessions with the configured MCP servers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, TypeVar

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, Tool

from pulse.config import MCP_TOKEN_VAR, Settings

# Codes for which the server confirms that nothing was changed.
SAFE_ERROR_CODES = frozenset(
    {
        "INVALID_INPUT",
        "AUTH_REQUIRED",
        "PERMISSION_DENIED",
        "NOT_FOUND",
        "NOT_ALLOWED",
        "RATE_LIMITED",
        "UPSTREAM_ERROR",
    }
)
UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"

T = TypeVar("T")


class MCPClientError(RuntimeError):
    """The server could not be reached or did not complete the handshake."""


class ToolCallError(RuntimeError):
    """A tool call failed. `unknown` means the action may have happened."""

    def __init__(self, tool: str, code: str, message: str) -> None:
        super().__init__(f"{tool} failed ({code}): {message}")
        self.tool = tool
        self.code = code
        self.message = message

    @property
    def unknown(self) -> bool:
        return self.code not in SAFE_ERROR_CODES


def _payload(result: CallToolResult) -> dict[str, Any] | None:
    if isinstance(result.structured_content, dict) and result.structured_content:
        return result.structured_content
    for item in result.content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            try:
                data = json.loads(text)
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


def parse_result(tool: str, result: CallToolResult) -> dict[str, Any]:
    payload = _payload(result)
    error = payload.get("error") if payload else None
    if result.is_error or error is not None:
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            raise ToolCallError(tool, error["code"], str(error.get("message", "")))
        text = " ".join(getattr(item, "text", "") for item in result.content).strip()
        raise ToolCallError(tool, UNKNOWN_OUTCOME, text[:300] or "unrecognized error")
    if payload is None:
        raise ToolCallError(tool, UNKNOWN_OUTCOME, "the server returned an unreadable result")
    return payload


class MCPSession:
    def __init__(self, name: str, client: Client, tools: dict[str, Tool], timeout: float) -> None:
        self.name = name
        self.client = client
        self.tools = tools
        self.timeout = timeout

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call a tool once. Writes are never retried here."""
        try:
            with anyio.fail_after(self.timeout):
                result = await self.client.call_tool(
                    tool, arguments, read_timeout_seconds=self.timeout
                )
        except TimeoutError as exc:
            raise ToolCallError(
                tool, UNKNOWN_OUTCOME, f"no response within {self.timeout:g}s"
            ) from exc
        except Exception as exc:
            raise ToolCallError(tool, UNKNOWN_OUTCOME, _describe(exc)) from exc
        return parse_result(tool, result)


def _leaves(exc: BaseException) -> Iterable[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _leaves(inner)
    else:
        yield exc


def _describe(exc: BaseException) -> str:
    leaf = next(iter(_leaves(exc)))
    return f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__


@asynccontextmanager
async def open_client(settings: Settings, name: str, statuses: list[int]) -> AsyncIterator[Client]:
    """Open an authenticated Streamable HTTP client. Tests replace this with an in-process one."""
    server = settings.mcp.servers[name]
    token = settings.secrets.mcp_token()
    if token is None:
        raise MCPClientError(f"{MCP_TOKEN_VAR} is not set; add it to .env")

    async def record(response: httpx2.Response) -> None:
        if response.status_code >= 400:
            statuses.append(response.status_code)

    timeout = httpx2.Timeout(
        30.0, read=max(server.connect_timeout_seconds, server.call_timeout_seconds) + 10
    )
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token.get_secret_value()}"},
        timeout=timeout,
        event_hooks={"response": [record]},
    ) as http:
        transport = streamable_http_client(server.url, http_client=http)
        async with Client(transport, cache=None, validate_tool_results=False) as client:
            yield client


def _connect_error(name: str, url: str, statuses: list[int], exc: BaseException) -> MCPClientError:
    status = statuses[-1] if statuses else None
    if status == 401:
        detail = f"HTTP 401: check that {MCP_TOKEN_VAR} matches the server's token"
    elif status == 421:
        detail = "HTTP 421: the server's MCP_PUBLIC_URL does not match this URL"
    elif status is not None:
        detail = f"HTTP {status}"
    elif isinstance(exc, TimeoutError):
        detail = "timed out"
    else:
        detail = _describe(exc)
    return MCPClientError(f"cannot connect to MCP server {name!r} at {url}: {detail}")


async def _list_tools(client: Client) -> dict[str, Tool]:
    tools: dict[str, Tool] = {}
    cursor: str | None = None
    while True:
        page = await client.list_tools(cursor=cursor)
        tools.update((tool.name, tool) for tool in page.tools)
        cursor = page.next_cursor
        if not cursor:
            return tools


async def _run(
    settings: Settings,
    names: list[str],
    action: Callable[[dict[str, MCPSession]], Awaitable[T]],
) -> T:
    sessions: dict[str, MCPSession] = {}
    outcome: list[T] = []
    failure: Exception | None = None
    connecting: str | None = None
    statuses: dict[str, list[int]] = {name: [] for name in names}
    # The deadline wraps the whole stack because transports open their own task groups.
    scope = anyio.CancelScope()
    try:
        with scope:
            async with AsyncExitStack() as stack:
                for name in names:
                    connecting = name
                    server = settings.mcp.servers[name]
                    scope.deadline = anyio.current_time() + server.connect_timeout_seconds
                    client = await stack.enter_async_context(
                        open_client(settings, name, statuses[name])
                    )
                    tools = await _list_tools(client)
                    sessions[name] = MCPSession(name, client, tools, server.call_timeout_seconds)
                scope.deadline = float("inf")
                connecting = None
                # Keep the action's own errors out of the transport's exception groups.
                try:
                    outcome.append(await action(sessions))
                except Exception as exc:
                    failure = exc
    except MCPClientError:
        raise
    except Exception as exc:
        if connecting is not None:
            url = settings.mcp.servers[connecting].url
            cause = TimeoutError() if scope.cancelled_caught else exc
            raise _connect_error(connecting, url, statuses[connecting], cause) from exc
        if failure is None and not outcome:
            raise MCPClientError(f"MCP session ended unexpectedly: {_describe(exc)}") from exc
        # A failure while closing does not change the recorded outcome.
    if connecting is not None:
        url = settings.mcp.servers[connecting].url
        raise _connect_error(connecting, url, statuses[connecting], TimeoutError())
    if failure is not None:
        raise failure
    if not outcome:
        raise MCPClientError("MCP session ended unexpectedly")
    return outcome[0]


def run_with_servers(
    settings: Settings,
    names: Iterable[str],
    action: Callable[[dict[str, MCPSession]], Awaitable[T]],
) -> T:
    """Connect to each server, list its tools, run `action`, and disconnect."""
    return asyncio.run(_run(settings, list(dict.fromkeys(names)), action))
