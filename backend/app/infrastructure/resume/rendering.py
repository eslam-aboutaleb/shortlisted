"""Tailored-resume rendering (§2.4.5).

The template is the ATS-safety boundary: an ATS parses text, so the rendered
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
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final

from jinja2 import Environment

from app.domain.resume import ContentBlock
from app.infrastructure.resume.ats_validation import (
    AtsValidationReport,
    validate_ats_artifact,
)
from app.infrastructure.resume.ats_verify import (
    extract_pdf_text,
    verify_date_fields_ascii,
)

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

#: How many render-verify-fix passes a verified render
#: gets. One pass is the common case (a clean render);
#: the extra passes exist to auto-fix date fields an
#: ATS cannot parse, not to iterate on layout.
MAX_VERIFICATION_ITERATIONS: Final[int] = 3

#: The two date-field shapes `verify_date_fields_ascii`
#: flags, as fix patterns: a year range joined by an
#: en-dash becomes the same range joined by an ASCII
#: hyphen, and a year joined to a dangling en-dash
#: becomes a year with a trailing hyphen.
_EN_DASH_RANGE_FIX: Final[re.Pattern[str]] = re.compile(r"(\d{4})\s*–\s*(\d{4})")  # noqa: RUF001 - the character under test
_BARE_YEAR_EN_DASH_FIX: Final[re.Pattern[str]] = re.compile(r"(\d{4})\s*–(?!\s*\d)")  # noqa: RUF001 - the character under test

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
      /* A font whose ligature glyphs have a bad Unicode map makes
         `ti`, `fi`, `ft` extract as other letters, and an ATS reads
         `producMon`. Spelling every ligature out as plain letters
         means there is no ligature glyph to mis-map. */
      font-variant-ligatures: none;
      font-feature-settings: "liga" 0, "clig" 0, "dlig" 0;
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
        is_header = index == 0 and block.heading is None
        lines = _render_lines(block.text, join_wrapped=not is_header)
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


_ROUND_TRIP_WORD: Final[re.Pattern[str]] = re.compile(r"\w+", re.UNICODE)
#: How many differing words a round-trip report lists. The counts
#: are always complete; only the sample is capped.
_ROUND_TRIP_SAMPLE: Final[int] = 20


@dataclass(frozen=True, slots=True)
class RoundTripReport:
    """Whether the PDF's text layer reads back as the source text.

    Words are compared as a multiset, case-folded, ignoring
    punctuation, bullets and line breaks, so wrapping and layout
    never matter but a changed, dropped or garbled word does.
    `missing` are source words the PDF does not carry, `unexpected`
    are words the PDF carries that the source does not.
    """

    matches: bool
    source_words: int
    extracted_words: int
    missing: tuple[str, ...] = ()
    unexpected: tuple[str, ...] = ()
    missing_count: int = 0
    unexpected_count: int = 0


def verify_text_round_trip(
    blocks: Sequence[ContentBlock], extracted_text: str, *, title: str = "Resume"
) -> RoundTripReport:
    """Compare the source blocks' text with the text read back from the PDF."""
    expected: list[str] = []
    render_blocks = build_render_blocks(blocks)
    if not render_blocks or not render_blocks[0].name:
        expected.extend(_ROUND_TRIP_WORD.findall(title.casefold()))
    for block in render_blocks:
        if block.name:
            expected.extend(_ROUND_TRIP_WORD.findall(block.name.casefold()))
        if block.heading:
            expected.extend(_ROUND_TRIP_WORD.findall(block.heading.casefold()))
        for line in block.lines:
            expected.extend(_ROUND_TRIP_WORD.findall(line.text.casefold()))
    actual = _ROUND_TRIP_WORD.findall(extracted_text.casefold())
    expected_counts = Counter(expected)
    actual_counts = Counter(actual)
    missing_counter = expected_counts - actual_counts
    unexpected_counter = actual_counts - expected_counts
    return RoundTripReport(
        matches=not missing_counter and not unexpected_counter,
        source_words=len(expected),
        extracted_words=len(actual),
        missing=tuple(sorted(missing_counter)[:_ROUND_TRIP_SAMPLE]),
        unexpected=tuple(sorted(unexpected_counter)[:_ROUND_TRIP_SAMPLE]),
        missing_count=sum(missing_counter.values()),
        unexpected_count=sum(unexpected_counter.values()),
    )


@dataclass(frozen=True, slots=True)
class VerifiedPdfRender:
    """A rendered PDF plus the verdict of verifying it.

    `iterations` is how many render passes were
    needed (one for a clean render); `date_fixes_applied`
    is how many en-dash date fields were rewritten in
    the source blocks before the final render.
    """

    pdf_bytes: bytes
    report: AtsValidationReport
    iterations: int
    date_fixes_applied: int
    round_trip: RoundTripReport | None = None


async def render_resume_pdf_verified(
    blocks: Sequence[ContentBlock],
    *,
    title: str = "Resume",
    max_iterations: int = MAX_VERIFICATION_ITERATIONS,
) -> VerifiedPdfRender:
    """Render a PDF and verify it, fixing date fields in a loop.

    Each pass renders, re-extracts the text with the
    independent extractor and checks the date fields an
    ATS cannot parse (en-dash year ranges). When a
    violation is found, the source blocks are rewritten
    with ASCII hyphens and the PDF is rendered again,
    up to `max_iterations` passes. A render whose
    violations cannot be fixed in the source (the text
    did not come from the blocks) stops early with the
    violations still in its report.
    """
    if max_iterations < 1:
        raise ValueError("max_iterations must be at least 1")
    current = tuple(blocks)
    pdf_bytes = b""
    report: AtsValidationReport | None = None
    iterations = 0
    fixes_applied = 0
    for _ in range(max_iterations):
        iterations += 1
        pdf_bytes = await render_resume_pdf(current, title=title)
        report = validate_ats_artifact(pdf_bytes, filename="resume.pdf")
        violations = verify_date_fields_ascii(extract_pdf_text(pdf_bytes))
        if not violations:
            break
        current, fixes = _fix_date_fields(current)
        if fixes == 0:
            break
        fixes_applied += fixes
    assert report is not None  # the loop always runs once
    return VerifiedPdfRender(
        pdf_bytes=pdf_bytes,
        report=report,
        iterations=iterations,
        date_fixes_applied=fixes_applied,
        round_trip=verify_text_round_trip(current, extract_pdf_text(pdf_bytes), title=title),
    )


def _fix_date_fields(
    blocks: tuple[ContentBlock, ...],
) -> tuple[tuple[ContentBlock, ...], int]:
    """Rewrite en-dash date fields in the blocks as ASCII hyphens.

    Pure over the blocks: the source blocks are never
    mutated; fixed blocks are copies. Returns the new
    blocks and how many fields were rewritten, so the
    caller can tell "fixed" from "nothing to fix".
    """
    fixed: list[ContentBlock] = []
    fixes = 0
    for block in blocks:
        text, range_fixes = _EN_DASH_RANGE_FIX.subn(r"\1-\2", block.text)
        text, bare_fixes = _BARE_YEAR_EN_DASH_FIX.subn(r"\1-", text)
        block_fixes = range_fixes + bare_fixes
        fixes += block_fixes
        fixed.append(block if block_fixes == 0 else replace(block, text=text))
    return tuple(fixed), fixes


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


def _render_lines(text: str, *, join_wrapped: bool = True) -> list[RenderLine]:
    """Rejoin PDF wraps without losing source words, bullets or field boundaries."""
    lines: list[RenderLine] = []
    separated = True
    for raw in text.splitlines():
        if not raw.strip():
            separated = True
            continue
        classified = _classify_line(raw)
        if classified is None:
            separated = True
            continue
        if join_wrapped and lines and not separated and _continues_line(lines[-1], classified):
            previous = lines[-1]
            lines[-1] = RenderLine(kind=previous.kind, text=previous.text + " " + classified.text)
        else:
            lines.append(classified)
        separated = False
    return lines


def _continues_line(previous: RenderLine, current: RenderLine) -> bool:
    if current.kind == "bullet" or previous.text.endswith((".", "!", "?", ":")):
        return False
    # Contacts, dated role headers and labelled skill groups are independent rows.
    boundary = r"@|\||\b(?:19|20)\d{2}\b|^[^:]{1,65}:|^(?:B\.Sc|M\.Sc|MBA)\b"
    if re.search(r"@|\||\b(?:19|20)\d{2}\b", previous.text) or re.search(boundary, current.text):
        return False
    return current.kind == "paragraph"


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
    "MAX_VERIFICATION_ITERATIONS",
    "PlaywrightResumeRenderer",
    "RenderBlock",
    "RenderLine",
    "VerifiedPdfRender",
    "build_render_blocks",
    "render_resume_docx",
    "render_resume_html",
    "render_resume_pdf",
    "render_resume_pdf_verified",
]
