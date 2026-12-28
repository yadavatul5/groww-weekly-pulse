from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from mcp import Client
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field

from pulse.deliver.mcp_client import open_client as real_open_client

__all__ = ["FakeMCP", "real_open_client"]


class DocResult(BaseModel):
    status: Literal["appended"]
    document_id: str
    title: str
    url: str
    characters_added: int


class EmailResult(BaseModel):
    status: Literal["sent"]
    message_id: str
    thread_id: str


def _ok(payload: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))], structured_content=payload
    )


def _error(code: str) -> CallToolResult:
    payload = {"error": {"code": code, "message": f"fake {code}"}}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))], is_error=True
    )


class FakeMCP:
    """An in-process stand-in for email-docs-mcp that records every call."""

    def __init__(self, rename: dict[str, str] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.failures: dict[str, list[str]] = {}
        self.overrides: dict[str, dict[str, Any]] = {}
        self.connections = 0
        rename = rename or {}
        self.server = MCPServer("fake-email-docs")

        def append_to_google_doc(
            document: Annotated[str, Field(min_length=1)],
            text: Annotated[str, Field(min_length=1, max_length=50_000)],
            start_on_new_line: bool = True,
            tab_id: str | None = None,
        ) -> Annotated[CallToolResult, DocResult]:
            args: dict[str, Any] = {"document": document, "text": text}
            if tab_id:
                args["tab_id"] = tab_id
            return self._handle(
                "append_to_google_doc",
                args,
                {
                    "status": "appended",
                    "document_id": document,
                    "title": "Groww_reviews",
                    "url": f"https://docs.google.com/document/d/{document}/edit",
                    "characters_added": len(text),
                },
            )

        def send_email(
            to: Annotated[list[str], Field(min_length=1)],
            subject: Annotated[str, Field(min_length=1, max_length=250)],
            body: Annotated[str, Field(min_length=1)],
            cc: list[str] = [],  # noqa: B006
            bcc: list[str] = [],  # noqa: B006
            html_body: str | None = None,
        ) -> Annotated[CallToolResult, EmailResult]:
            return self._handle(
                "send_email",
                {"to": to, "subject": subject, "body": body},
                {"status": "sent", "message_id": "msg-1", "thread_id": "thread-1"},
            )

        for fn in (append_to_google_doc, send_email):
            name = rename.get(fn.__name__, fn.__name__)
            if name:
                self.server.add_tool(fn, name=name)

    def _handle(self, tool: str, args: dict[str, Any], payload: dict[str, Any]) -> CallToolResult:
        self.calls.append((tool, args))
        queue = self.failures.get(tool)
        if queue:
            return _error(queue.pop(0))
        return _ok({**payload, **self.overrides.get(tool, {})})

    @property
    def tools_called(self) -> list[str]:
        return [tool for tool, _ in self.calls]

    @asynccontextmanager
    async def open_client(self, settings: Any, name: str, statuses: list[int]) -> AsyncIterator:
        self.connections += 1
        async with Client(self.server, cache=None, validate_tool_results=False) as client:
            yield client
