"""Unit tests for the CV parsers (spec §26).

The parsers decide what text the profile extractor is allowed to believe, so
their refusals matter as much as their extraction. What is pinned here:

* a file whose bytes contradict its extension is refused, which is what stops a
  renamed `.docx` from reaching `python-docx` and failing obscurely;
* a `.docx` with no text layer is refused rather than parsed into an empty
  profile, and OCR is deliberately not applied;
* a short `.docx` is warned about but accepted, because a one-page CV is
  legitimately under the floor;
* table cells are extracted, because CVs put employers and dates in tables and
  dropping them loses real evidence.

The PDFs here are built with `reportlab` (a dev dependency) rather than checked
in as binaries, so the fixture is reproducible and the test states what it
contains.
"""

from __future__ import annotations

import io

import pytest

from app.domain.common.errors import PermanentError
from app.infrastructure.crypto.document_parser import (
    SUPPORTED_CONTENT_TYPES,
    SUPPORTED_EXTENSIONS,
    DocxDocumentParser,
    ParsedDocument,
    PdfDocumentParser,
    PlainTextDocumentParser,
    _normalize_whitespace,
)

pytestmark = pytest.mark.unit


def _docx_bytes(
    paragraphs: list[str], *, table: list[list[str]] | None = None
) -> bytes:
    """A real .docx built in memory, so the parser sees a real archive."""
    from docx import Document

    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if table is not None:
        for row in table:
            cells = document.add_table(rows=1, cols=len(row)).rows[0].cells
            for cell, value in zip(cells, row, strict=True):
                cell.text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class TestSupportedSets:
    def test_only_the_four_documented_extensions_are_accepted(self) -> None:
        """The allow-list is the second line of defence after the API's own."""
        assert {".pdf", ".docx", ".txt", ".md"} == SUPPORTED_EXTENSIONS

    def test_no_unsupported_extension_sneaks_in(self) -> None:
        assert ".doc" not in SUPPORTED_EXTENSIONS
        assert ".rtf" not in SUPPORTED_EXTENSIONS

    def test_the_content_types_match_the_extensions(self) -> None:
        assert "application/pdf" in SUPPORTED_CONTENT_TYPES
        assert (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            in SUPPORTED_CONTENT_TYPES
        )


class TestNormalizeWhitespace:
    def test_runs_of_spaces_collapse(self) -> None:
        assert _normalize_whitespace("a    b\tc") == "a b c"

    def test_at_most_one_blank_line_survives(self) -> None:
        assert _normalize_whitespace("a\n\n\n\n\nb") == "a\n\nb"

    def test_soft_hyphens_and_zero_width_marks_are_removed(self) -> None:
        """These survive PDF extraction and would break evidence-span offsets."""
        raw = "de\u00advelop\u200b\u200c\ufeffment"

        assert _normalize_whitespace(raw) == "development"

    def test_non_breaking_space_becomes_a_plain_space(self) -> None:
        assert _normalize_whitespace("a\u00a0b") == "a b"

    def test_windows_line_endings_are_normalised(self) -> None:
        assert _normalize_whitespace("a\r\nb") == "a\nb"

    def test_it_is_deterministic(self) -> None:
        """Offsets are computed against this text, so it is part of the contract."""
        source = "a  b\n\n\nc\u00a0d"
        assert _normalize_whitespace(source) == _normalize_whitespace(source)


class TestPdfDocumentParser:
    def _pdf_bytes(self, lines: list[str]) -> bytes:
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas

        buffer = io.BytesIO()
        page = canvas.Canvas(buffer, pagesize=letter)
        for index, line in enumerate(lines):
            page.drawString(72, 720 - index * 14, line)
        page.showPage()
        page.save()
        return buffer.getvalue()

    def test_supports_by_extension_and_by_content_type(self) -> None:
        parser = PdfDocumentParser()

        assert parser.supports("cv.pdf", None) is True
        assert parser.supports("cv.txt", "application/pdf") is True
        assert parser.supports("cv.txt", "text/plain") is False

    async def test_text_is_extracted_from_a_real_pdf(self) -> None:
        parser = PdfDocumentParser()
        data = self._pdf_bytes(["Eslam Aboutaleb", "Backend Engineer"])

        parsed = await parser.parse(data, filename="cv.pdf")

        assert isinstance(parsed, ParsedDocument)
        assert "Backend Engineer" in parsed.text
        assert parsed.page_count == 1
        assert parsed.metadata["parser"] == "pdfminer.six"

    async def test_a_thin_pdf_is_flagged_rather_than_trusted(self) -> None:
        """Two lines is under the usable floor, so the document is reported as
        probably scanned instead of becoming a two-fact profile."""
        parsed = await PdfDocumentParser().parse(
            self._pdf_bytes(["Eslam Aboutaleb"]), filename="cv.pdf"
        )

        assert parsed.is_scanned is True

    async def test_a_full_page_of_text_is_not_flagged(self) -> None:
        lines = [
            f"Line {index}: built a platform with FastAPI and Postgres."
            for index in range(8)
        ]

        parsed = await PdfDocumentParser().parse(
            self._pdf_bytes(lines), filename="cv.pdf"
        )

        assert parsed.is_scanned is False
        assert "FastAPI" in parsed.text

    async def test_a_file_without_the_pdf_magic_bytes_is_refused(self) -> None:
        """A renamed file is caught on content, not on its extension."""
        with pytest.raises(PermanentError, match="magic bytes"):
            await PdfDocumentParser().parse(b"not a pdf at all", filename="cv.pdf")


class TestDocxDocumentParser:
    def test_supports_by_extension_and_by_content_type(self) -> None:
        parser = DocxDocumentParser()

        assert parser.supports("cv.docx", None) is True
        assert parser.supports(
            "cv.bin",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        assert parser.supports("cv.pdf", None) is False

    async def test_paragraphs_are_extracted(self) -> None:
        data = _docx_bytes(["Eslam Aboutaleb", "Backend Engineer"])

        parsed = await DocxDocumentParser().parse(data, filename="cv.docx")

        assert "Eslam Aboutaleb" in parsed.text
        assert parsed.metadata["parser"] == "python-docx"

    async def test_table_cells_are_extracted(self) -> None:
        """A CV routinely puts employers and dates in a table; dropping those
        cells loses real evidence."""
        data = _docx_bytes(["Experience"], table=[["Acme", "2020-2024"]])

        parsed = await DocxDocumentParser().parse(data, filename="cv.docx")

        assert "Acme" in parsed.text
        assert "2020-2024" in parsed.text

    async def test_a_short_document_is_warned_about_but_accepted(self) -> None:
        """Short is not the same as empty: a one-page CV can be under the floor."""
        parsed = await DocxDocumentParser().parse(
            _docx_bytes(["Eslam"]), filename="cv.docx"
        )

        assert parsed.text == "Eslam"
        assert parsed.metadata["warnings"], (
            "a thin CV must warn rather than be rejected"
        )

    async def test_a_document_with_no_text_is_refused(self) -> None:
        """An empty profile would look like a candidate with no experience."""
        with pytest.raises(PermanentError, match="no text at all"):
            await DocxDocumentParser().parse(_docx_bytes([]), filename="cv.docx")

    async def test_a_file_without_the_zip_magic_bytes_is_refused(self) -> None:
        with pytest.raises(PermanentError, match=r"does not look like a \.docx"):
            await DocxDocumentParser().parse(b"%PDF-1.7 not really", filename="cv.docx")

    async def test_a_corrupt_archive_is_reported_as_a_parse_failure(self) -> None:
        with pytest.raises(PermanentError, match="could not parse"):
            await DocxDocumentParser().parse(
                b"PK\x03\x04 truncated", filename="cv.docx"
            )


class TestPlainTextDocumentParser:
    def test_supports_txt_and_markdown(self) -> None:
        parser = PlainTextDocumentParser()

        assert parser.supports("cv.txt", None) is True
        assert parser.supports("cv.md", None) is True
        assert parser.supports("cv.txt", "text/markdown") is True
        assert parser.supports("cv.pdf", None) is False

    async def test_text_is_returned_normalised(self) -> None:
        parsed = await PlainTextDocumentParser().parse(
            b"Eslam  \r\n\r\n\r\nBackend Engineer", filename="cv.txt"
        )

        assert parsed.text == "Eslam\n\nBackend Engineer"
        assert parsed.is_scanned is False
