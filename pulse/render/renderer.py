"""Render a `PulseNote` as markdown, an email body, and a doc payload."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from pulse.models import PulseNote

_ENV = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    undefined=StrictUndefined,
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)
_ENV.policies["json.dumps_kwargs"] = {"sort_keys": True, "ensure_ascii": False}

ARROWS = {"up": "▲", "down": "▼", "flat": "▶"}


@dataclass(frozen=True)
class Rendered:
    markdown: str
    email: str
    doc: str

    @property
    def files(self) -> dict[str, str]:
        return {"pulse.md": self.markdown, "email.txt": self.email, "doc.json": self.doc}


def subject(run_id: str) -> str:
    return f"Groww Weekly Pulse — {run_id}"


def _render(template: str, note: PulseNote, **context: object) -> str:
    return _ENV.get_template(template).render(note=note, arrows=ARROWS, **context)


def render_markdown(note: PulseNote) -> str:
    return _render("pulse.md.j2", note)


def render_email(note: PulseNote, run_id: str, doc_url: str | None = None) -> str:
    return _render("email.txt.j2", note, subject=subject(run_id), doc_url=doc_url)


def render_doc(note: PulseNote, run_id: str) -> str:
    payload = json.loads(_render("doc.j2", note, subject=subject(run_id)))
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


DOC_SEPARATOR = "─" * 40


def render_doc_text(note: PulseNote, run_id: str) -> str:
    """Flatten the doc payload into the plain text appended to the running Google Doc."""
    lines: list[str] = []
    for block in json.loads(render_doc(note, run_id))["blocks"]:
        kind = block["type"]
        if kind == "heading":
            if block["level"] == 1:
                lines.append(block["text"])
            else:
                lines += ["", block["text"]]
        elif kind == "paragraph":
            lines.append(block["text"])
        elif kind == "numbered_list":
            for i, item in enumerate(block["items"], 1):
                lines.append(f"{i}. {item['bold']}{item['text']}")
        elif kind == "quote":
            lines.append(f'"{block["text"]}" — {block["attribution"]}')
        else:
            raise ValueError(f"unknown doc block {kind!r}")
    lines += ["", DOC_SEPARATOR, ""]
    return "\n".join(lines) + "\n"


def render_email_body(note: PulseNote, run_id: str, doc_url: str) -> str:
    """The email body without the `Subject:` line kept in `email.txt`."""
    _, _, body = render_email(note, run_id, doc_url).partition("\n\n")
    return body


def render_all(note: PulseNote, run_id: str) -> Rendered:
    return Rendered(render_markdown(note), render_email(note, run_id), render_doc(note, run_id))


def count_words(text: str) -> int:
    """Count whitespace-separated words, ignoring markdown markers and symbols."""
    return sum(1 for token in text.split() if any(ch.isalnum() for ch in token))
