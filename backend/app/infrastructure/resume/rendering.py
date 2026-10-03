"""Tailored-resume rendering (§2.4.5).

The template is the ATS-safety boundary (master plan
§2.7, risk R6): an ATS parses text, so the rendered
resume is a single column of real text in standard
web-safe fonts. No images, no multi-column CSS, no
downloaded fonts, no JavaScript - anything an ATS
cannot read is a silent rejection, and the template
is written so none of those things can appear.

PDF rendering goes through the Playwright/Chromium
already installed for the browser layer (`page.pdf()`),
so no WeasyPrint/cairo/pango system dependency is
added, and Unicode and RTL text (Egyptian names)
render correctly because Chromium shapes them with
system fonts. DOCX rendering uses python-docx,
already a dependency.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from jinja2 import Environment

from app.domain.resume import ContentBlock

#: The bullet glyphs a CV line may start with. The
#: same set the domain's block splitter recognises,
#: so a line the tailor sees as a bullet renders as
#: a list item. Rendered as a real `<li>`, the glyph
#: itself is dropped: the list item draws its own.
_BULLET_MARKERS: Final[tuple[str, ...]] = (
    "-",
    "*",
    "•",
    "–",  # noqa: RUF001 - a real CV bullet glyph, not punctuation
    "—",
    "‣",
    "◦",
)

#: Boring, documented Chromium flags. The same set
#: `BrowserManager` launches with: nothing stealthy,
#: nothing that would make the render non-deterministic.
_CHROMIUM_ARGS: Final[tuple[str, ...]] = (
    "--disable-dev-shm-usage",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
)

#: A4 at 96 dpi, the CSS pixel size the template is
#: laid out for.
_A4_WIDTH: Final[int] = 794
_A4_HEIGHT: Final[int] = 1123

#: The ATS-safe template. Single column by construction:
#: no `column-count`, no flex/grid, no floats. Fonts are
#: the web-safe stack. `dir="auto"` lets Unicode and RTL
#: names (Egyptian Arabic) bidi correctly. Untrusted CV
#: text is auto-escaped by the environment, never
#: interpolated raw.
ATS_SAFE_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{{ title }}</title>
  <style>
    @page { size: A4; margin: 16mm 15mm; }
    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      font-family: Arial, "Helvetica Neue", Helvetica, sans-serif;
      font-size: 10.5pt;
      line-height: 1.45;
      color: #111111;
      background: #ffffff;
    }
    h1 { font-size: 16pt; margin: 0 0 2pt 0; }
    h2 {
      font-size: 11.5pt;
      margin: 10pt 0 4pt 0;
      border-bottom: 0.75pt solid #666666;
      padding-bottom: 1pt;
    }
    p { margin: 0 0 5pt 0; }
    ul { margin: 0 0 5pt 0; padding-left: 14pt; }
    li { margin: 0 0 2pt 0; }
    .emphasized h2, .emphasized p, .emphasized li { font-weight: 700; }
  </style>
</head>
<body dir="auto">
{% if not blocks or not blocks[0].name %}
<h1>{{ title }}</h1>
{% endif %}
{% for block in blocks %}
{% if block.name %}
<h1>{{ block.name }}</h1>
{% endif %}
<section{% if block.emphasized %} class="emphasized"{% endif %}>
{% if block.heading %}
<h2>{{ block.heading }}</h2>
{% endif %}
{% set ns = namespace(in_list=false) %}
{% for line in block.lines %}
{% if line.kind == "bullet" %}
{% if not ns.in_list %}<ul>{% set ns.in_list = true %}{% endif %}
<li>{{ line.text }}</li>
{% else %}
{% if ns.in_list %}</ul>{% set ns.in_list = false %}{% endif %}
<p>{{ line.text }}</p>
{% endif %}
{% endfor %}
{% if ns.in_list %}</ul>{% endif %}
</section>
{% endfor %}
</body>
</html>
"""

_ENV = Environment(
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)

_TEMPLATE = _ENV.from_string(ATS_SAFE_TEMPLATE)


@dataclass(frozen=True, slots=True)
class RenderLine:
    """One line of a block, classified for the template.

    `kind` is `"bullet"` for a line that starts with a
    bullet glyph (rendered as a list item) and
    `"paragraph"` for anything else.
    """

    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class RenderBlock:
    """One content block as the template sees it.

    `name` is set only for the header block - the first
    block of a CV, which carries the candidate's name
    and contact lines and no heading. Its first line
    becomes the document's `<h1>`; the rest render as
    paragraphs.
    """

    heading: str | None
    name: str | None
    lines: tuple[RenderLine, ...]
    emphasized: bool = False


def build_render_blocks(
    blocks: Sequence[ContentBlock],
) -> tuple[RenderBlock, ...]:
    """Classify the tailor's blocks into the render model.

    Pure: the source blocks are never mutated, and every
    line of every block survives into exactly one render
    line, so nothing the candidate wrote can be lost - or
    invented - by rendering.
    """
    render_blocks: list[RenderBlock] = []
    for index, block in enumerate(blocks):
        lines = _render_lines(block.text)
        is_header = index == 0 and block.heading is None
        name: str | None = None
        if is_header and lines:
            name = lines[0].text
            lines = lines[1:]
        render_blocks.append(
            RenderBlock(
                heading=block.heading,
                name=name,
                lines=tuple(lines),
                emphasized=block.emphasized,
            )
        )
    return tuple(render_blocks)


def render_resume_html(blocks: Sequence[ContentBlock], *, title: str = "Resume") -> str:
    """Render content blocks to the ATS-safe HTML template."""
    return _TEMPLATE.render(title=title, blocks=build_render_blocks(blocks))


async def render_resume_pdf(blocks: Sequence[ContentBlock], *, title: str = "Resume") -> bytes:
    """Render content blocks to a PDF with headless Chromium.

    `page.pdf()` exists only in headless mode, which is how
    the browser is launched. One browser instance per
    render: rendering is a rare, user-initiated action, and
    a fresh context guarantees no state (cookies, storage,
    network) leaks between resumes.
    """
    from playwright.async_api import ViewportSize, async_playwright

    html = render_resume_html(blocks, title=title)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True,
            args=list(_CHROMIUM_ARGS),
        )
        try:
            context = await browser.new_context(
                viewport=ViewportSize(width=_A4_WIDTH, height=_A4_HEIGHT),
                accept_downloads=False,
            )
            page = await context.new_page()
            # The HTML is fully self-contained - no external
            # resources - so "load" is reached immediately.
            await page.set_content(html, wait_until="load")
            return await page.pdf(format="A4", print_background=True)
        finally:
            await browser.close()


def render_resume_docx(blocks: Sequence[ContentBlock], *, title: str = "Resume") -> bytes:
    """Render the same blocks to a DOCX.

    The default python-docx template is single-column with
    standard fonts, which is exactly the ATS-safe shape;
    nothing here changes the section layout.
    """
    from docx import Document

    document = Document()
    render_blocks = build_render_blocks(blocks)
    if not render_blocks or not render_blocks[0].name:
        document.add_heading(title, level=0)
    for block in render_blocks:
        if block.name is not None:
            document.add_heading(block.name, level=0)
        if block.heading is not None:
            document.add_heading(block.heading, level=1)
        for line in block.lines:
            if line.kind == "bullet":
                document.add_paragraph(line.text, style="List Bullet")
            else:
                document.add_paragraph(line.text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@dataclass(frozen=True, slots=True)
class PlaywrightResumeRenderer:
    """The infrastructure implementation of the render port.

    Satisfies `app.application.resume.render.ResumeRenderer`
    structurally: the application layer sees the port, not
    Playwright.
    """

    async def render_pdf(self, blocks: tuple[ContentBlock, ...], *, title: str = "Resume") -> bytes:
        return await render_resume_pdf(blocks, title=title)

    async def render_docx(
        self, blocks: tuple[ContentBlock, ...], *, title: str = "Resume"
    ) -> bytes:
        return render_resume_docx(blocks, title=title)


def _render_lines(text: str) -> list[RenderLine]:
    """The render lines of a block's text, in order."""
    lines: list[RenderLine] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        classified = _classify_line(line)
        if classified is not None:
            lines.append(classified)
    return lines


def _classify_line(line: str) -> RenderLine | None:
    """Classify one line, or `None` for a decorative underline.

    A line made up entirely of bullet glyphs - the
    Markdown `---` under a heading - is decoration,
    not content: it carries no words, and rendering
    it as a bullet would put a dash list into the
    resume.
    """
    stripped = line.strip()
    if len(stripped) > 1 and stripped[0] in _BULLET_MARKERS:
        if all(character in _BULLET_MARKERS for character in stripped):
            return None
        return RenderLine(kind="bullet", text=stripped[1:].strip())
    return RenderLine(kind="paragraph", text=stripped)


__all__ = [
    "ATS_SAFE_TEMPLATE",
    "PlaywrightResumeRenderer",
    "RenderBlock",
    "RenderLine",
    "build_render_blocks",
    "render_resume_docx",
    "render_resume_html",
    "render_resume_pdf",
]
