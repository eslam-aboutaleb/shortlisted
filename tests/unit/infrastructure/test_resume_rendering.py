"""Tailored-resume rendering: the ATS-safe template (§2.4.5).

The template is the ATS-safety boundary (risk R6): an ATS parses text,
so the rendered resume must be a single column of real text in
standard web-safe fonts. These tests pin the template's
structural guarantees - no images, no multi-column
layout, no web fonts, escaped untrusted content - and
the DOCX render, which must round-trip through
python-docx.
"""

from __future__ import annotations

import io
from dataclasses import replace

import pytest
from docx import Document

from app.domain.resume import ContentBlock, extract_blocks
from app.infrastructure.resume.rendering import (
    render_resume_docx,
    render_resume_html,
)

pytestmark = pytest.mark.unit

_CV_TEXT = """\
Jane Candidate
Senior Backend Engineer

SUMMARY
-------
Backend engineer with 8 years of experience building distributed systems.

EXPERIENCE
----------
Senior Backend Engineer, Acme Systems (2021 - present)
- Designed the job-matching service that serves 2M requests a day
- Cut p99 latency from 900ms to 120ms by moving hot paths to Go

SKILLS
------
- Python
- Go
"""


def _blocks(text: str = _CV_TEXT) -> tuple[ContentBlock, ...]:
    return extract_blocks(text)


class TestRenderResumeHtml:
    def test_the_html_carries_every_line_of_the_cv(self) -> None:
        html = render_resume_html(_blocks(), title="Jane Candidate")
        for line in (
            "Jane Candidate",
            "Senior Backend Engineer",
            "SUMMARY",
            "Backend engineer with 8 years of experience",
            "Designed the job-matching service that serves 2M requests a day",
            "Cut p99 latency from 900ms to 120ms by moving hot paths to Go",
            "SKILLS",
            "Python",
            "Go",
        ):
            assert line in html

    def test_the_template_is_single_column(self) -> None:
        html = render_resume_html(_blocks(), title="Jane Candidate")
        # No multi-column layout of any flavour.
        assert "column-count" not in html
        assert "columns:" not in html
        assert "display: flex" not in html
        assert "display:flex" not in html
        assert "display: grid" not in html
        assert "display:grid" not in html
        assert "float:" not in html

    def test_the_template_has_no_images_and_no_web_fonts(self) -> None:
        html = render_resume_html(_blocks(), title="Jane Candidate")
        # Headers are text, never images; fonts are the
        # web-safe stack, never a downloaded face.
        assert "<img" not in html
        assert "url(" not in html
        assert "@font-face" not in html
        assert "Arial" in html

    def test_bullet_lines_become_list_items(self) -> None:
        html = render_resume_html(_blocks(), title="Jane Candidate")
        assert "<ul>" in html
        assert "<li>Python</li>" in html
        assert "<li>Go</li>" in html
        # The source bullet glyph is not duplicated: the
        # list item already renders one.
        assert "<li>- Python</li>" not in html

    def test_headings_become_heading_elements(self) -> None:
        html = render_resume_html(_blocks(), title="Jane Candidate")
        assert "<h2>SUMMARY</h2>" in html
        assert "<h2>EXPERIENCE</h2>" in html
        # The first block's first line is the document name.
        assert "<h1>Jane Candidate</h1>" in html

    def test_untrusted_cv_text_is_escaped(self) -> None:
        blocks = extract_blocks("<script>alert('xss')</script>\nSUMMARY\n-------\nok")
        html = render_resume_html(blocks, title="t")
        assert "<script>" not in html
        assert "&lt;script&gt;" in html

    def test_emphasis_is_styling_only(self) -> None:
        blocks = tuple(replace(block, emphasized=True) for block in _blocks())
        html = render_resume_html(blocks, title="Jane Candidate")
        assert 'class="emphasized"' in html
        # Emphasis never changes the words.
        assert "Python" in html
        assert "2M requests" in html

    def test_an_rtl_name_renders_with_dir_auto(self) -> None:
        # The Arabic script is deliberate: an Egyptian
        # name must render and extract intact. The CV
        # mixes scripts, which is exactly where a
        # renderer can silently break.
        blocks = extract_blocks(
            "أحمد محمد\nمهندس برمجيات أول\n\nSUMMARY\n-------\nمهندس برمجيات"  # noqa: RUF001
        )
        html = render_resume_html(blocks, title="أحمد محمد")
        assert 'dir="auto"' in html
        assert "أحمد محمد" in html
        assert "مهندس برمجيات" in html

    def test_the_html_declares_utf8(self) -> None:
        html = render_resume_html(_blocks(), title="Jane Candidate")
        assert 'charset="utf-8"' in html

    def test_a_title_is_used_when_the_cv_has_no_name_block(self) -> None:
        blocks = extract_blocks("SUMMARY\n-------\nEngineer with 5 years.")
        html = render_resume_html(blocks, title="Untitled CV")
        assert "<h1>Untitled CV</h1>" in html


class TestRenderResumeDocx:
    def test_the_docx_is_a_real_word_document(self) -> None:
        data = render_resume_docx(_blocks(), title="Jane Candidate")
        # A DOCX is a zip archive.
        assert data.startswith(b"PK\x03\x04")

    def test_the_docx_round_trips_through_python_docx(self) -> None:
        data = render_resume_docx(_blocks(), title="Jane Candidate")
        document = Document(io.BytesIO(data))
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        assert "Jane Candidate" in text
        assert "SUMMARY" in text
        assert "Backend engineer with 8 years of experience" in text
        assert "Python" in text

    def test_the_docx_keeps_bullets_and_single_column(self) -> None:
        data = render_resume_docx(_blocks(), title="Jane Candidate")
        document = Document(io.BytesIO(data))
        bullets = [
            paragraph for paragraph in document.paragraphs if paragraph.style.name == "List Bullet"
        ]
        assert [paragraph.text for paragraph in bullets] == [
            "Designed the job-matching service that serves 2M requests a day",
            "Cut p99 latency from 900ms to 120ms by moving hot paths to Go",
            "Python",
            "Go",
        ]
        # The default template is single-column; nothing here
        # adds a section break or columns.
        assert len(document.sections) == 1

    def test_the_docx_escapes_nothing_but_keeps_text_verbatim(self) -> None:
        blocks = extract_blocks("Jane <Candidate>\nSUMMARY\n-------\n5 < 10 years")
        data = render_resume_docx(blocks, title="t")
        document = Document(io.BytesIO(data))
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        assert "Jane <Candidate>" in text
        assert "5 < 10 years" in text


def test_pdf_wraps_and_short_skills_are_not_section_headings():
    from app.infrastructure.resume.rendering import build_render_blocks

    text = (
        "Eslam Example\nAI Engineer\nme@example.test\n\nProfessional Summary\n"
        "Builds reliable AI systems using\nPython and FastAPI.\n\nTechnical Skills\n"
        "AI evaluation: RAGAS,\nLangSmith\nBackend: FastAPI,\nFlask\n"
    )
    blocks = extract_blocks(text)
    assert [block.heading for block in blocks] == [None, "Professional Summary", "Technical Skills"]
    rendered = build_render_blocks(blocks)
    assert rendered[0].name == "Eslam Example"
    assert rendered[1].lines[0].text == "Builds reliable AI systems using Python and FastAPI."
    assert rendered[2].lines[0].text == "AI evaluation: RAGAS, LangSmith"
    html = render_resume_html(blocks)
    assert "<h2>LangSmith</h2>" not in html
    assert "<h2>Flask</h2>" not in html
    assert "<h1>Eslam Example</h1>" in html


def test_bullet_wraps_preserve_bullet_identity_and_numeric_claims():
    from app.infrastructure.resume.rendering import build_render_blocks

    blocks = extract_blocks(
        "EXPERIENCE\n- Served 1000 users using\nPython and Go\n- Reduced latency 20%."
    )
    lines = build_render_blocks(blocks)[0].lines
    assert len(lines) == 2
    assert lines[0].kind == "bullet" and lines[0].text == "Served 1000 users using Python and Go"
    assert lines[1].text == "Reduced latency 20%."
