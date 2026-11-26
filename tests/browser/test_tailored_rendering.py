"""Browser tests: tailored-resume rendering (§2.4.5).

These run the real Playwright/Chromium pipeline:
`page.pdf()` on the ATS-safe template. The
properties pinned here are the ones an ATS
depends on: the artifact is a real PDF, it is
single-column (text extracts in reading order,
not interleaved across columns), every page has
a text layer, and every line of the source CV
survives the round trip - including an Egyptian
name in Arabic script.
"""

from __future__ import annotations

import io

import pytest
from docx import Document

from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.resume import extract_blocks
from app.infrastructure.crypto.document_parser import PdfDocumentParser
from app.infrastructure.resume.ats_validation import validate_ats_artifact
from app.infrastructure.resume.rendering import (
    PlaywrightResumeRenderer,
    render_resume_docx,
)

pytestmark = [pytest.mark.browser, pytest.mark.slow]

#: A CV with a header block, two sections and bullets -
#: the shape that most exposes column interleaving.
CV_TEXT = """\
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
- Mentored three engineers to promotion

SKILLS
------
- Python
- Go
"""

#: An Egyptian name and headline, in Arabic script.
RTL_CV_TEXT = """\
أحمد محمد
مهندس برمجيات أول

SUMMARY
-------
مهندس برمجيات بخبرة ثماني سنوات في بناء الأنظمة الموزعة.
"""

#: NFKC folds the Farsi presentation forms a PDF producer may
#: shape for yeh and heh (U+FBFC..U+FBFF and U+FBAA..U+FBAD)
#: to U+06CC and U+06BE, not the standard Arabic U+064A and
#: U+0647. Fold them back so an extracted phrase compares equal
#: whichever codepoint the producer emitted.
_ARABIC_YEH_HEH_FOLD = str.maketrans("\u06cc\u06be", "\u064a\u0647")


@pytest.fixture
def renderer() -> PlaywrightResumeRenderer:
    return PlaywrightResumeRenderer()


class TestTailoredRendering:
    async def test_page_pdf_produces_a_real_pdf(
        self, renderer: PlaywrightResumeRenderer
    ) -> None:
        pdf_bytes = await renderer.render_pdf(
            extract_blocks(CV_TEXT), title="Jane Candidate"
        )
        assert pdf_bytes.startswith(b"%PDF-")
        parsed = await PdfDocumentParser().parse(pdf_bytes, filename="resume.pdf")
        assert parsed.text.strip()
        assert parsed.page_count == 1
        assert not parsed.is_scanned

    async def test_the_rendered_pdf_is_single_column_in_reading_order(
        self, renderer: PlaywrightResumeRenderer
    ) -> None:
        # A multi-column layout interleaves text from the
        # columns, so section headings and the bullets of
        # one block would not extract in order. A single
        # column does.
        pdf_bytes = await renderer.render_pdf(
            extract_blocks(CV_TEXT), title="Jane Candidate"
        )
        parsed = await PdfDocumentParser().parse(pdf_bytes, filename="resume.pdf")
        text = parsed.text
        assert text.index("SUMMARY") < text.index("EXPERIENCE")
        assert text.index("EXPERIENCE") < text.index("SKILLS")
        # The experience bullets stay together, in order.
        assert (
            text.index("Designed the job-matching")
            < text.index("Cut p99 latency")
            < text.index("Mentored three engineers")
        )

    async def test_every_cv_line_survives_the_round_trip(
        self, renderer: PlaywrightResumeRenderer
    ) -> None:
        pdf_bytes = await renderer.render_pdf(
            extract_blocks(CV_TEXT), title="Jane Candidate"
        )
        parsed = await PdfDocumentParser().parse(pdf_bytes, filename="resume.pdf")
        normalized = DEFAULT_NORMALIZER.normalize(parsed.text)
        for line in CV_TEXT.splitlines():
            if line.strip() and not set(line.strip()) <= {"-"}:
                assert DEFAULT_NORMALIZER.normalize(line) in normalized, (
                    f"the CV line {line!r} was lost in the render"
                )

    async def test_the_rendered_pdf_passes_ats_validation(
        self, renderer: PlaywrightResumeRenderer
    ) -> None:
        pdf_bytes = await renderer.render_pdf(
            extract_blocks(CV_TEXT), title="Jane Candidate"
        )
        report = validate_ats_artifact(pdf_bytes, filename="resume.pdf")
        assert report.valid, report.violations
        assert report.page_count <= 2
        assert report.text_extractable
        assert report.images_only_pages == ()

    async def test_an_egyptian_name_renders_and_extracts(
        self, renderer: PlaywrightResumeRenderer
    ) -> None:
        # Unicode/RTL safety: an Egyptian name must survive
        # rendering and extraction intact, not become mojibake
        # or an empty box.
        #
        # PDF text extraction returns RTL runs in visual order:
        # pdfminer reads the content stream and does not reorder
        # bidi runs, so an Arabic phrase may extract reversed.
        # The assertion pins that every character survived the
        # round trip (no mojibake, no empty box) in either
        # reading direction. Logical-order extraction of Arabic
        # CVs is a recorded limitation (see the Hazards section
        # of docs/architecture.md). The extracted text is also
        # folded with _ARABIC_YEH_HEH_FOLD because NFKC maps
        # the yeh and heh presentation forms to Farsi codepoints.
        pdf_bytes = await renderer.render_pdf(
            extract_blocks(RTL_CV_TEXT), title="أحمد محمد"
        )
        parsed = await PdfDocumentParser().parse(pdf_bytes, filename="resume.pdf")
        normalized = DEFAULT_NORMALIZER.normalize(parsed.text).translate(
            _ARABIC_YEH_HEH_FOLD
        )
        name = DEFAULT_NORMALIZER.normalize("أحمد محمد")
        assert name in normalized or name[::-1] in normalized
        headline = DEFAULT_NORMALIZER.normalize("مهندس برمجيات أول")
        assert headline in normalized or headline[::-1] in normalized

    async def test_the_docx_render_round_trips(
        self, renderer: PlaywrightResumeRenderer
    ) -> None:
        data = await renderer.render_docx(
            extract_blocks(CV_TEXT), title="Jane Candidate"
        )
        assert data.startswith(b"PK\x03\x04")
        document = Document(io.BytesIO(data))
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        assert "Jane Candidate" in text
        assert "Designed the job-matching service" in text
        assert any(
            paragraph.style.name == "List Bullet" for paragraph in document.paragraphs
        )

    async def test_the_docx_render_is_available_without_a_browser(
        self,
    ) -> None:
        # DOCX rendering is pure python-docx: it must not
        # need Chromium at all.
        data = render_resume_docx(extract_blocks(CV_TEXT), title="Jane Candidate")
        assert data.startswith(b"PK\x03\x04")
