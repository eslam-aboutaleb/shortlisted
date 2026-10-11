"""ATS format validation for rendered resume artifacts (§2.4.6).

An ATS (applicant tracking system) parses the PDF, not
the pixels. A resume that looks perfect to a human but
parses as empty text, five pages, or a wall of images
is silently rejected before a human ever sees it. This
module re-parses a rendered artifact with the same
pdfminer pipeline the uploader uses and reports every
format rule the artifact breaks, so a render that
cannot be read is refused before it is stored.

Every rule is checked and every failure is reported:
the caller gets the full list, not just the first hit,
so one render can be fixed in one pass.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import PurePath
from typing import Any, Final

from app.domain.candidate.career import CandidateProfile
from app.infrastructure.resume.ats_verify import (
    ContactVerificationReport,
    DateFieldViolation,
    GarbledViolation,
    KeywordCoverageReport,
    ReadingOrderReport,
    compute_keyword_coverage,
    detect_garbled_output,
    validate_reading_order,
    verify_contact_details,
    verify_date_fields_ascii,
)

#: A CV longer than two pages is the classic ATS failure:
#: most parsers and recruiters truncate long resumes. The
#: cap is a deliberate product decision, recorded here as
#: one constant rather than a scattered magic number.
MAX_PAGES: Final[int] = 2

#: A rendered resume is text. A megabyte-scale artifact
#: means something went wrong - an embedded image, a
#: font subset gone bad - and no ATS will wait for it.
MAX_ARTIFACT_BYTES: Final[int] = 2 * 1024 * 1024

_PDF_MAGIC = b"%PDF-"


@dataclass(frozen=True, slots=True)
class AtsValidationReport:
    """The verdict of validating one rendered artifact.

    `valid` is the conjunction of every rule; `violations`
    carries the human-readable reason for each broken rule,
    so a failed render can be explained, not just refused.
    """

    valid: bool
    filename: str
    size_bytes: int
    page_count: int
    text_extractable: bool
    images_only_pages: tuple[int, ...] = ()
    violations: tuple[str, ...] = ()
    #: The verification fields below are populated only
    #: when the caller supplies the context they need
    #: (`posting_keywords` and `profile`); otherwise they
    #: stay `None` and the report is exactly what it was.
    contact_verification: ContactVerificationReport | None = None
    keyword_coverage: KeywordCoverageReport | None = None
    date_field_violations: tuple[DateFieldViolation, ...] | None = None
    garbled_violations: tuple[GarbledViolation, ...] | None = None
    reading_order: ReadingOrderReport | None = None

    @property
    def violation_count(self) -> int:
        return len(self.violations)

    def as_dict(self) -> dict[str, Any]:
        """The report as a JSON-safe dict, for the version row."""
        return {
            "valid": self.valid,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "page_count": self.page_count,
            "text_extractable": self.text_extractable,
            "images_only_pages": list(self.images_only_pages),
            "violations": list(self.violations),
            "contact_verification": (
                asdict(self.contact_verification) if self.contact_verification is not None else None
            ),
            "keyword_coverage": (
                asdict(self.keyword_coverage) if self.keyword_coverage is not None else None
            ),
            "date_field_violations": (
                [asdict(violation) for violation in self.date_field_violations]
                if self.date_field_violations is not None
                else None
            ),
            "garbled_violations": (
                [asdict(violation) for violation in self.garbled_violations]
                if self.garbled_violations is not None
                else None
            ),
            "reading_order": (
                asdict(self.reading_order) if self.reading_order is not None else None
            ),
        }


def safe_artifact_filename(filename: str) -> str:
    """Sanitize an artifact filename.

    Mirrors `_safe_filename` in `app.application.candidate.ingest_cv`:
    a filename is user-controlled text that may later appear in a
    prompt or a screenshot, so only its stem survives, cleaned to
    filename-safe characters. The extension is kept so the UI can
    label the artifact.
    """
    stem = PurePath(filename.strip().replace("\\", "/")).name
    cleaned = "".join(ch for ch in stem if ch.isalnum() or ch in "._- ")
    # A leading dot would make the artifact a hidden file.
    return cleaned.strip().strip(".")[:120] or "resume"


def validate_ats_artifact(
    pdf_bytes: bytes,
    *,
    filename: str = "resume.pdf",
    max_pages: int = MAX_PAGES,
    max_size_bytes: int = MAX_ARTIFACT_BYTES,
    posting_keywords: Sequence[str] | None = None,
    profile: CandidateProfile | None = None,
) -> AtsValidationReport:
    """Validate a rendered PDF against the ATS format rules.

    Checks, in order: the filename is a name and not a path,
    the artifact is within the size cap, it really is a PDF
    with at least one page, its page count is within the cap,
    and every page yields extractable text (no images-only
    sections). A non-PDF artifact cannot be re-parsed, so it
    is reported with the checks that do not need parsing and
    refused.

    When both `posting_keywords` and `profile` are supplied,
    the artifact is additionally verified: contact details as
    literal text, keyword coverage, en-dash date fields,
    garbled-output markers and single-column reading order.
    Those checks populate the report's verification fields;
    they never change `valid`, which stays the format verdict,
    so callers that pass no context get exactly the report
    they always got.
    """
    violations: list[str] = []
    sanitized = safe_artifact_filename(filename)
    if _is_unsafe_filename(filename):
        violations.append(f"filename {filename!r} is not ATS-safe; use {sanitized!r}")
    size_bytes = len(pdf_bytes)
    if size_bytes > max_size_bytes:
        violations.append(f"artifact is {size_bytes} bytes, over the {max_size_bytes} byte cap")
    if not pdf_bytes.startswith(_PDF_MAGIC):
        violations.append("the artifact is not a PDF")
        return AtsValidationReport(
            valid=False,
            filename=sanitized,
            size_bytes=size_bytes,
            page_count=0,
            text_extractable=False,
            violations=tuple(violations),
        )

    pages = _extract_pages(pdf_bytes)
    page_count = len(pages)
    if page_count == 0:
        violations.append("the artifact has no pages")
    if page_count > max_pages:
        violations.append(f"the artifact has {page_count} pages, over the {max_pages}-page cap")
    # An images-only page is one whose text layer is empty:
    # an ATS reads text, so a page without any is a picture
    # the ATS cannot see.
    images_only = tuple(number for number, text in enumerate(pages, start=1) if not text.strip())
    if images_only:
        violations.append(f"page(s) {list(images_only)} hold no extractable text")
    text_extractable = any(text.strip() for text in pages)
    if not text_extractable:
        violations.append("the artifact has no extractable text at all")

    verification = _verify_artifact(pages, posting_keywords, profile)

    return AtsValidationReport(
        valid=not violations,
        filename=sanitized,
        size_bytes=size_bytes,
        page_count=page_count,
        text_extractable=text_extractable,
        images_only_pages=images_only,
        violations=tuple(violations),
        **verification,
    )


def _verify_artifact(
    pages: list[str],
    posting_keywords: Sequence[str] | None,
    profile: CandidateProfile | None,
) -> dict[str, Any]:
    """The verification fields, or all-`None` when context is missing.

    The checks need the full text and both context inputs;
    without them the fields stay `None`, which is how a
    caller tells "not run" from "ran and clean".
    """
    if posting_keywords is None or profile is None:
        return {
            "contact_verification": None,
            "keyword_coverage": None,
            "date_field_violations": None,
            "garbled_violations": None,
            "reading_order": None,
        }
    full_text = "\n".join(pages)
    return {
        "contact_verification": verify_contact_details(full_text, profile),
        "keyword_coverage": compute_keyword_coverage(
            full_text,
            list(posting_keywords),
        ),
        "date_field_violations": tuple(verify_date_fields_ascii(full_text)),
        "garbled_violations": tuple(detect_garbled_output(full_text)),
        "reading_order": validate_reading_order(full_text),
    }


def _is_unsafe_filename(filename: str) -> bool:
    """Whether a filename is a path or carries control characters.

    Path separators and traversal make a filename a filesystem
    operation rather than a name; control characters make it
    unspeakable. Ordinary punctuation is merely ugly, not unsafe,
    and is handled by the sanitizer.
    """
    stripped = filename.strip()
    return (
        "/" in stripped
        or "\\" in stripped
        or stripped.startswith(".")
        or any(ord(character) < 32 for character in stripped)
    )


def _extract_pages(pdf_bytes: bytes) -> list[str]:
    """Per-page text, with the same pdfminer settings the uploader uses.

    Synchronous on purpose: this is a pure function over bytes, and the
    async port that wraps it (`AtsArtifactValidator`) runs it in a worker
    thread. The artifact is bounded by the two-page cap, so the blocking
    time is bounded too.
    """
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams, LTTextContainer

    pages: list[str] = []
    for layout in extract_pages(io.BytesIO(pdf_bytes), laparams=LAParams(all_texts=True)):
        parts = [element.get_text() for element in layout if isinstance(element, LTTextContainer)]
        pages.append("".join(parts))
    return pages


__all__ = [
    "MAX_ARTIFACT_BYTES",
    "MAX_PAGES",
    "AtsValidationReport",
    "ContactVerificationReport",
    "DateFieldViolation",
    "GarbledViolation",
    "KeywordCoverageReport",
    "ReadingOrderReport",
    "safe_artifact_filename",
    "validate_ats_artifact",
]
