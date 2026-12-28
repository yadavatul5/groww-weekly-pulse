"""Versioned LLM prompts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

PROMPT_VERSIONS = {"pick_quotes": "v2", "actions": "v2", "compose": "v2"}

_ENV = Environment(
    loader=FileSystemLoader(Path(__file__).parent),
    undefined=StrictUndefined,
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


def render_prompt(name: str, **context: Any) -> str:
    return _ENV.get_template(f"{name}.{PROMPT_VERSIONS[name]}.md").render(**context)
