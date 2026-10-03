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
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any, Final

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
) -> AtsValidationReport:
    """Validate a rendered PDF against the ATS format rules.

    Checks, in order: the filename is a name and not a path,
    the artifact is within the size cap, it really is a PDF
    with at least one page, its page count is within the cap,
    and every page yields extractable text (no images-only
    sections). A non-PDF artifact cannot be re-parsed, so it
    is reported with the checks that do not need parsing and
    refused.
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

    return AtsValidationReport(
        valid=not violations,
        filename=sanitized,
        size_bytes=size_bytes,
        page_count=page_count,
        text_extractable=text_extractable,
        images_only_pages=images_only,
        violations=tuple(violations),
    )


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
    "safe_artifact_filename",
    "validate_ats_artifact",
]
