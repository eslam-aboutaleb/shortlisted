"""ATS format validation of rendered artifacts (§2.4.6).

An ATS parses the PDF, not the pixels. Each format rule
has its own test here: page cap, text extractability,
images-only pages, file size cap and filename
sanitization. The fixtures are real reportlab PDFs built
in-repo, so the validation runs against the same kind of
bytes a render produces.
"""

from __future__ import annotations

import io

import pytest
from reportlab.pdfgen import canvas

from app.infrastructure.resume.ats_validation import (
    MAX_ARTIFACT_BYTES,
    MAX_PAGES,
    safe_artifact_filename,
    validate_ats_artifact,
)

pytestmark = pytest.mark.unit


def _pdf(lines: list[str], *, pages: int = 1) -> bytes:
    """A real PDF with a text layer, built in-repo."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for page_index in range(pages):
        y = 780.0
        for line in lines:
            pdf.drawString(72, y, line)
            y -= 14
        if page_index < pages - 1:
            pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _blank_pdf(*, pages: int = 1) -> bytes:
    """A real PDF whose pages carry no text at all.

    This is what an images-only page looks like to a text
    extractor: valid PDF, zero extractable characters.
    """
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for page_index in range(pages):
        if page_index < pages - 1:
            pdf.showPage()
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


class TestValidateAtsArtifact:
    def test_a_one_page_text_pdf_passes(self) -> None:
        report = validate_ats_artifact(
            _pdf(["Jane Candidate", "Senior Backend Engineer"]),
            filename="resume.pdf",
        )
        assert report.valid
        assert report.page_count == 1
        assert report.text_extractable
        assert report.images_only_pages == ()
        assert report.violations == ()
        assert report.size_bytes > 0
        assert report.filename == "resume.pdf"

    def test_a_pdf_over_the_page_cap_is_rejected(self) -> None:
        report = validate_ats_artifact(
            _pdf(["Jane Candidate"], pages=MAX_PAGES + 1),
            filename="resume.pdf",
        )
        assert not report.valid
        assert report.page_count == MAX_PAGES + 1
        assert any("page" in violation for violation in report.violations)

    def test_a_pdf_at_exactly_the_page_cap_passes(self) -> None:
        report = validate_ats_artifact(
            _pdf(["Jane Candidate"], pages=MAX_PAGES),
            filename="resume.pdf",
        )
        assert report.valid
        assert report.page_count == MAX_PAGES

    def test_a_pdf_with_no_text_at_all_is_rejected(self) -> None:
        report = validate_ats_artifact(_blank_pdf(), filename="resume.pdf")
        assert not report.valid
        assert report.text_extractable is False
        assert report.images_only_pages == (1,)
        assert any("text" in violation for violation in report.violations)

    def test_a_pdf_with_one_images_only_page_is_rejected(self) -> None:
        # Page one has text, page two is blank: an images-only
        # section anywhere in the document fails the artifact.
        buffer = io.BytesIO()
        pdf = canvas.Canvas(buffer)
        pdf.drawString(72, 780.0, "Jane Candidate")
        pdf.showPage()  # commit page one
        pdf.showPage()  # page two: no text drawn
        pdf.save()
        report = validate_ats_artifact(buffer.getvalue(), filename="resume.pdf")
        assert not report.valid
        assert report.text_extractable is True
        assert report.images_only_pages == (2,)
        assert any("page" in violation for violation in report.violations)

    def test_an_oversized_artifact_is_rejected(self) -> None:
        pdf_bytes = _pdf(["Jane Candidate"])
        report = validate_ats_artifact(
            pdf_bytes,
            filename="resume.pdf",
            max_size_bytes=len(pdf_bytes) - 1,
        )
        assert not report.valid
        assert any("byte" in violation for violation in report.violations)

    def test_the_default_size_cap_is_bounded(self) -> None:
        # The cap is a deliberate constant, not an open end.
        assert MAX_ARTIFACT_BYTES <= 16 * 1024 * 1024

    def test_a_non_pdf_is_rejected(self) -> None:
        report = validate_ats_artifact(b"this is not a pdf", filename="resume.pdf")
        assert not report.valid
        assert report.text_extractable is False
        assert report.page_count == 0
        assert any("PDF" in violation for violation in report.violations)

    def test_a_path_filename_is_rejected_and_sanitized(self) -> None:
        report = validate_ats_artifact(
            _pdf(["Jane Candidate"]),
            filename="../../etc/passwd.pdf",
        )
        assert not report.valid
        assert any("filename" in violation for violation in report.violations)
        # The report carries the sanitized name, not the raw one.
        assert report.filename == "passwd.pdf"

    def test_every_failure_is_reported_together(self) -> None:
        # A bad artifact gets the full list, not just the first hit.
        report = validate_ats_artifact(
            _blank_pdf(pages=MAX_PAGES + 1),
            filename="../../evil.pdf",
            max_size_bytes=1,
        )
        assert report.violation_count >= 3

    def test_the_report_is_json_safe(self) -> None:
        report = validate_ats_artifact(_pdf(["Jane Candidate"]), filename="resume.pdf")
        as_dict = report.as_dict()
        assert as_dict["valid"] is True
        assert isinstance(as_dict["violations"], list)
        assert isinstance(as_dict["images_only_pages"], list)


class TestSafeArtifactFilename:
    def test_strips_directory_components(self) -> None:
        assert safe_artifact_filename("../../etc/passwd.pdf") == "passwd.pdf"
        assert safe_artifact_filename("a\\b\\cv.pdf") == "cv.pdf"

    def test_drops_unsafe_characters(self) -> None:
        assert safe_artifact_filename("my: cv?.pdf") == "my cv.pdf"
        assert safe_artifact_filename("résumé (final).pdf") == "résumé final.pdf"

    def test_an_empty_result_falls_back_to_resume(self) -> None:
        assert safe_artifact_filename("   ") == "resume"
        assert safe_artifact_filename("???.pdf") == "pdf"

    def test_the_result_is_length_bounded(self) -> None:
        assert len(safe_artifact_filename("a" * 300)) == 120
