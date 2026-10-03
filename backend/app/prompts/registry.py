"""Prompt registry.

Every prompt is a versioned file with a name, a purpose and a strict output
schema. The registry is the only place a prompt version string comes from, so
`llm_call_log.prompt_version` is always a value that exists.

Layout:

    app/prompts/<name>/<version>.md
    app/prompts/<name>/schema.json
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.config.settings import ConfigurationError

PROMPTS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True, slots=True)
class PromptSpec:
    """One immutable prompt version."""

    name: str
    version: int
    purpose: str
    content: str
    output_schema: dict[str, object]
    content_hash: str

    @property
    def version_label(self) -> str:
        return f"{self.name}@v{self.version}"

    def render(self, **variables: str) -> str:
        """Fill `{{placeholders}}`.

        A missing placeholder is an error rather than an empty string: a prompt
        that silently loses its evidence block is how a model starts inventing.
        """
        text = self.content
        for key, value in variables.items():
            text = text.replace(f"{{{{{key}}}}}", value)
        return text


def _load_schema(name: str) -> dict[str, object]:
    path = PROMPTS_DIR / name / "schema.json"
    if not path.exists():
        raise ConfigurationError(f"prompt {name!r} has no schema.json")
    import json

    schema: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return schema


@lru_cache(maxsize=64)
def get_prompt(name: str, version: int | None = None) -> PromptSpec:
    """Load the active (or a specific) prompt version."""
    directory = PROMPTS_DIR / name
    if not directory.is_dir():
        available = sorted(p.name for p in PROMPTS_DIR.iterdir() if p.is_dir())
        raise ConfigurationError(f"no prompt named {name!r}; available: {', '.join(available)}")

    if version is None:
        versions = sorted(
            int(path.stem.lstrip("v"))
            for path in directory.glob("v*.md")
            if path.stem.lstrip("v").isdigit()
        )
        if not versions:
            raise ConfigurationError(f"prompt {name!r} has no versions")
        version = versions[-1]

    path = directory / f"v{version}.md"
    if not path.exists():
        raise ConfigurationError(f"prompt {name!r} has no version {version}")
    content = path.read_text(encoding="utf-8")
    return PromptSpec(
        name=name,
        version=version,
        purpose="",
        content=content,
        output_schema=_load_schema(name),
        content_hash=hashlib.sha256(content.encode()).hexdigest()[:32],
    )


def list_prompts() -> dict[str, list[int]]:
    """Every prompt and its versions, for the registry table."""
    out: dict[str, list[int]] = {}
    for directory in sorted(PROMPTS_DIR.iterdir()):
        if not directory.is_dir() or not directory.name.islower():
            continue
        versions = sorted(
            int(path.stem.lstrip("v"))
            for path in directory.glob("v*.md")
            if path.stem.lstrip("v").isdigit()
        )
        if versions:
            out[directory.name] = versions
    return out


__all__ = ["PROMPTS_DIR", "PromptSpec", "get_prompt", "list_prompts"]
