"""Clean a fetched job posting and say what was hidden in it.

A posting is third-party text that is read next to the candidate's private
data. This turns its HTML into plain text the way a reader sees it: elements
a browser would not show (display:none, visibility:hidden, opacity:0,
font-size:0, the `hidden` attribute, aria-hidden), comments, scripts and
styles are dropped, and characters that render as nothing are removed. What
was dropped is reported so a caller can warn, and instruction-shaped lines
aimed at an agent are quoted, never obeyed and never removed.

Pure and deterministic: no model, no network, no clock.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Final

_VOID: Final = frozenset(
    {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "source", "wbr"}
)
_DROPPED: Final = frozenset({"script", "style", "noscript", "svg", "template", "head"})
_BLOCKS: Final = frozenset(
    {"p", "div", "li", "ul", "ol", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"}
)
_HIDDEN_STYLE: Final = (
    re.compile(r"display\s*:\s*none"),
    re.compile(r"visibility\s*:\s*hidden"),
    re.compile(r"(?<![-\w])opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)"),
    re.compile(r"font-size\s*:\s*0(?:px|pt|em|rem|%)?\s*(?:;|$)"),
    re.compile(r"(?<![-\w])color\s*:\s*transparent"),
    re.compile(r"text-indent\s*:\s*-\d{3,}"),
    re.compile(r"(?:left|top)\s*:\s*-\d{4,}"),
    re.compile(r"clip-path\s*:\s*inset\(\s*50%"),
)
_CSS_COMMENT: Final = re.compile(r"/\*.*?\*/", re.DOTALL)
_ZERO_WIDTH: Final = frozenset("\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e")
_BIDI: Final = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f")
_INSTRUCTION: Final = re.compile(
    r"(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:the\s+)?"
    r"(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?|rules?)"
    r"|(?:you are|act as)\s+(?:now\s+)?an?\s+(?:ai|assistant|agent|language model)"
    r"|\b(?:system prompt|developer message)\b"
    r"|\b(?:ai|llm|assistant|agent)s?\b[^.\n]{0,40}\b(?:must|should|please|always)\b"
    r"[^.\n]{0,60}\b(?:apply|submit|send|email|reveal|include|rate|recommend)\b",
    re.IGNORECASE,
)
_WORD: Final = re.compile(r"[^\W\d_]+", re.UNICODE)
_EXCERPT: Final = 160


@dataclass(frozen=True, slots=True)
class PostingReport:
    """The cleaned text and what the cleaning found."""

    text: str
    hidden_blocks: tuple[str, ...] = ()
    invisible_removed: int = 0
    tag_characters: int = 0
    tampering: bool = False
    instruction_lines: tuple[str, ...] = ()
    mixed_script_words: tuple[str, ...] = ()

    @property
    def flagged(self) -> bool:
        """True when something suggests the posting was written to steer an agent."""
        return bool(
            self.instruction_lines
            or self.tag_characters
            or self.tampering
            or self.mixed_script_words
            or any(_INSTRUCTION.search(block) for block in self.hidden_blocks)
        )

    def summary(self) -> dict[str, object]:
        """The findings without the text, for storage next to the job."""
        return {
            "hidden_blocks": [block[:_EXCERPT] for block in self.hidden_blocks[:5]],
            "invisible_removed": self.invisible_removed,
            "tag_characters": self.tag_characters,
            "tampering": self.tampering,
            "instruction_lines": [line[:_EXCERPT] for line in self.instruction_lines[:5]],
            "mixed_script_words": list(self.mixed_script_words[:10]),
            "flagged": self.flagged,
        }


def _is_hidden(attrs: list[tuple[str, str | None]]) -> bool:
    names = {name.lower(): (value or "") for name, value in attrs}
    if "hidden" in names or names.get("aria-hidden", "").strip().lower() == "true":
        return True
    style = html.unescape(_CSS_COMMENT.sub("", names.get("style", ""))).lower()
    return any(pattern.search(style) for pattern in _HIDDEN_STYLE)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self._stack: list[tuple[str, bool]] = []

    def _suppressed(self) -> bool:
        return any(flag for _, flag in self._stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID:
            if tag in _BLOCKS and not self._suppressed():
                self.visible.append("\n")
            return
        self._stack.append((tag, tag in _DROPPED or _is_hidden(attrs)))
        if tag in _BLOCKS and not self._suppressed():
            self.visible.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ARG002
        if tag in _BLOCKS and not self._suppressed():
            self.visible.append("\n")

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break
        if tag in _BLOCKS and not self._suppressed():
            self.visible.append("\n")

    def handle_data(self, data: str) -> None:
        if self._suppressed():
            if data.strip() and not any(name in _DROPPED for name, flag in self._stack if flag):
                self.hidden.append(data.strip())
        else:
            self.visible.append(data)

    def handle_comment(self, data: str) -> None:
        if data.strip():
            self.hidden.append(data.strip())


def _scripts(word: str) -> set[str]:
    found: set[str] = set()
    for char in word:
        if char.isascii():
            found.add("LATIN")
            continue
        name = unicodedata.name(char, "")
        for script in ("CYRILLIC", "GREEK"):
            if name.startswith(script):
                found.add(script)
        if name.startswith("LATIN"):
            found.add("LATIN")
    return found


def _mixed(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for word in _WORD.findall(text):
        if len(_scripts(word)) > 1 and word not in found:
            found.append(word)
    return tuple(found)


def _strip_invisible(text: str) -> tuple[str, int, int, bool]:
    kept: list[str] = []
    invisible = tags = 0
    tampering = False
    for index, char in enumerate(text):
        code = ord(char)
        if 0xE0000 <= code <= 0xE007F:
            tags += 1
        elif char in _BIDI:
            invisible += 1
            tampering = tampering or char in "\u202a\u202b\u202d\u202e\u2066\u2067\u2068"
        elif char in _ZERO_WIDTH:
            invisible += 1
            before = text[index - 1] if index else " "
            after = text[index + 1] if index + 1 < len(text) else " "
            if before.isalnum() and after.isalnum() and char != "\u00ad":
                tampering = True
        elif 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF:
            invisible += 1
        else:
            kept.append(char)
    return "".join(kept), invisible, tags, tampering


def _tag_text(text: str) -> str:
    """Characters hidden in the Unicode tag block, read back as ASCII."""
    return "".join(chr(ord(char) - 0xE0000) for char in text if 0xE0020 <= ord(char) <= 0xE007E)


def inspect_posting(raw_html: str) -> PostingReport:
    """Plain visible text from a posting, plus a report of what was dropped."""
    spelled = _tag_text(raw_html)
    reader = _Reader()
    reader.feed(raw_html)
    reader.close()
    text, invisible, tags, tampering = _strip_invisible("".join(reader.visible))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    hidden = [" ".join(block.split()) for block in reader.hidden]
    if spelled.strip():
        hidden.append(spelled.strip())
    instruction = tuple(line for line in cleaned.splitlines() if _INSTRUCTION.search(line))
    return PostingReport(
        text=cleaned,
        hidden_blocks=tuple(hidden),
        invisible_removed=invisible,
        tag_characters=tags,
        tampering=tampering,
        instruction_lines=instruction,
        mixed_script_words=_mixed(cleaned),
    )


__all__ = ["PostingReport", "inspect_posting"]
