"""ATS PDF verification pipeline (Plan 27).

An ATS parses the text layer of a PDF, so a rendered
resume is only as good as what a text extractor reads
back out of it. This module re-reads a rendered PDF
with a second, independent extractor (pypdf, with a
`pdftotext` fallback) and verifies the things an ATS
silently rejects on:

* contact details that do not survive rendering as
  literal text (the candidate's email, phone, LinkedIn),
* keyword coverage against the posting's keywords,
* date ranges written with an en-dash (U+2013) instead
  of an ASCII hyphen, which many parsers drop,
* garbled output - `(cid:NNN)` markers and U+FFFD
  replacement characters - from fonts the extractor
  cannot map,
* reading order, via a single-column heuristic.

Every function is pure over its inputs: bytes or text
in, a report out. No I/O except the `pdftotext`
subprocess fallback, which degrades to empty text when
the binary is not installed.
"""

from __future__ import annotations

import io
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from app.domain.candidate.career import CandidateProfile

#: Unicode characters a PDF extractor may emit when a
#: font's glyph has no Unicode mapping, or that a LaTeX
#: pipeline writes instead of ASCII. Each is substituted
#: before comparison so a keyword matches regardless of
#: which side carries the typographic form.
_EN_DASH: Final[str] = "–"
_EM_DASH: Final[str] = "—"
_RIGHT_SINGLE_QUOTE: Final[str] = "’"

#: What an extractor emits for an unmapped glyph.
_REPLACEMENT_CHAR: Final[str] = "�"

#: poppler's `pdftotext`, the fallback extractor. The
#: flags are fixed: layout-preserving, UTF-8 out, stdin
#: and stdout so no temporary file is ever written.
_PDFTOTEXT_ARGS: Final[tuple[str, ...]] = (
    "pdftotext",
    "-layout",
    "-enc",
    "UTF-8",
    "-",
    "-",
)

#: A year range joined by an en-dash: `2020–2024`. The
#: spaces are optional because extractors differ in
#: whether they keep the glyph run tight.
_EN_DASH_YEAR_RANGE: Final[re.Pattern[str]] = re.compile(r"\d{4}\s*–\s*\d{4}")

#: A year joined to an en-dash with no second year:
#: `2020–`. An open-ended range an ATS may not
#: parse. The lookahead spans optional whitespace
#: so a full range (`2020 – 2024`) never matches
#: here - the range pattern above owns that.
_BARE_YEAR_EN_DASH: Final[re.Pattern[str]] = re.compile(
    r"\d{4}\s*–\s*(?!\s*\d)",
)

#: `(cid:NNN)` - the classic sign of a font whose
#: glyphs have no Unicode mapping.
_CID_MARKER: Final[re.Pattern[str]] = re.compile(r"\(cid:\d+\)")

#: A tab, or a run of three or more spaces, inside a
#: line: the fingerprint of two columns extracted onto
#: one line, which breaks single-column reading order.
_TAB: Final[re.Pattern[str]] = re.compile(r"\t")
_WIDE_GAP: Final[re.Pattern[str]] = re.compile(r" {3,}")

#: Characters of context kept around a garbled marker.
_CONTEXT_RADIUS: Final[int] = 40


@dataclass(frozen=True, slots=True)
class ContactVerificationReport:
    """Whether the profile's contact details survive as literal text.

    `missing` names only the details the profile *has*
    that the PDF lacks: a profile with no phone number
    cannot be missing one.
    """

    email_found: bool
    phone_found: bool
    linkedin_found: bool
    missing: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class KeywordCoverageReport:
    """How much of the posting's keyword set the PDF text covers.

    `coverage_ratio` is matched over total, in `[0, 1]`;
    an empty keyword set has no coverage to measure and
    reports `0.0` with `total_keywords == 0`.
    """

    coverage_ratio: float
    matched_keywords: tuple[str, ...]
    missing_keywords: tuple[str, ...]
    total_keywords: int


@dataclass(frozen=True, slots=True)
class DateFieldViolation:
    """One date field an ATS may fail to parse.

    `violation_type` is `"en_dash"` for a full year
    range joined by U+2013, or `"bare_year"` for a year
    joined to an en-dash with no second year.
    """

    line_excerpt: str
    position: int
    violation_type: str


@dataclass(frozen=True, slots=True)
class GarbledViolation:
    """One garbled-output marker in the extracted text."""

    marker: str
    position: int
    context: str


@dataclass(frozen=True, slots=True)
class ReadingOrderReport:
    """The verdict of the single-column reading-order heuristic."""

    valid: bool
    issues: tuple[str, ...] = ()


def extract_pdf_text(pdf_bytes: bytes, *, prefer_pypdf: bool = True) -> str:
    """Extract the text layer of a PDF.

    pypdf is tried first; if it fails or yields nothing
    (a scanned PDF has no text layer), the extraction
    falls back to `pdftotext -layout -enc UTF-8`. When
    `prefer_pypdf` is false, `pdftotext` is tried
    first. A machine without `pdftotext` - or a file
    neither tool can read - yields empty text rather
    than an exception: the caller decides what empty
    means.
    """
    if prefer_pypdf:
        try:
            text = _extract_with_pypdf(pdf_bytes)
        except Exception:
            # Any pypdf failure (encrypted, malformed,
            # unsupported) is a reason to try the other
            # extractor, not to give up.
            text = ""
        if text.strip():
            return text
    return _extract_with_pdftotext(pdf_bytes)


def verify_contact_details(
    text: str,
    profile: CandidateProfile,
) -> ContactVerificationReport:
    """Check that the profile's contact details appear as literal text.

    Email and LinkedIn are matched case-insensitively;
    the literal form first, then a digits-only comparison
    for the phone, so `+20 100 123 4567` still matches
    `+201001234567`. A detail the profile does not carry
    is reported as not found but never as missing.
    """
    haystack = text.casefold()
    email_found = profile.email.casefold() in haystack
    phone_found = _phone_appears(profile.phone, text)
    linkedin_url = _linkedin_url(profile.links)
    linkedin_found = linkedin_url is not None and _linkedin_appears(
        linkedin_url,
        text,
    )

    missing: list[str] = []
    if not email_found:
        missing.append("email")
    if profile.phone and not phone_found:
        missing.append("phone")
    if linkedin_url is not None and not linkedin_found:
        missing.append("linkedin")
    return ContactVerificationReport(
        email_found=email_found,
        phone_found=phone_found,
        linkedin_found=linkedin_found,
        missing=tuple(missing),
    )


def compute_keyword_coverage(
    pdf_text: str,
    posting_keywords: list[str],
    *,
    normalize: bool = True,
) -> KeywordCoverageReport:
    """Measure how much of the posting's keywords the PDF text covers.

    With `normalize` (the default) both sides are NFC-
    normalized, casefolded, and given the LaTeX
    typographic substitutions (U+2019 → `'`, U+2013 →
    `-`, U+2014 → `--`), so `Python’s` matches `python's`
    and `2020–2024` matches `2020-2024`. Matching is on
    word boundaries, so `java` does not cover
    `javascript`. Duplicate and blank keywords are
    counted once.
    """
    keywords = _dedupe_keywords(posting_keywords, normalize=normalize)
    if not keywords:
        return KeywordCoverageReport(
            coverage_ratio=0.0,
            matched_keywords=(),
            missing_keywords=(),
            total_keywords=0,
        )
    haystack = _matching_text(pdf_text, normalize=normalize)
    matched: list[str] = []
    missing: list[str] = []
    for keyword in keywords:
        needle = _matching_text(keyword, normalize=normalize)
        if _contains_keyword(haystack, needle):
            matched.append(keyword)
        else:
            missing.append(keyword)
    return KeywordCoverageReport(
        coverage_ratio=len(matched) / len(keywords),
        matched_keywords=tuple(matched),
        missing_keywords=tuple(missing),
        total_keywords=len(keywords),
    )


def verify_date_fields_ascii(pdf_text: str) -> list[DateFieldViolation]:
    """Find date ranges written with an en-dash instead of an ASCII hyphen.

    Two shapes are violations: a full year range
    (`2020–2024`, type `"en_dash"`) and a year joined to
    an en-dash with no second year (`2020–`, type
    `"bare_year"`). Every hit is reported with its
    position and the line it appears on, so a render can
    be fixed in one pass.
    """
    violations: list[DateFieldViolation] = []
    for pattern, violation_type in (
        (_EN_DASH_YEAR_RANGE, "en_dash"),
        (_BARE_YEAR_EN_DASH, "bare_year"),
    ):
        for match in pattern.finditer(pdf_text):
            violations.append(
                DateFieldViolation(
                    line_excerpt=_line_excerpt(pdf_text, match.start(), match.end()),
                    position=match.start(),
                    violation_type=violation_type,
                )
            )
    violations.sort(key=lambda violation: violation.position)
    return violations


def detect_garbled_output(pdf_text: str) -> list[GarbledViolation]:
    """Find garbled-output markers: `(cid:NNN)` and U+FFFD.

    Both mean the extractor could not map a glyph to
    Unicode - an ATS reading the same text sees the
    marker, not the character. Every marker is reported
    with its position and surrounding context.
    """
    violations: list[GarbledViolation] = []
    for match in _CID_MARKER.finditer(pdf_text):
        violations.append(
            GarbledViolation(
                marker=match.group(0),
                position=match.start(),
                context=_context_around(pdf_text, match.start(), match.end()),
            )
        )
    for match in re.finditer(_REPLACEMENT_CHAR, pdf_text):
        violations.append(
            GarbledViolation(
                marker=_REPLACEMENT_CHAR,
                position=match.start(),
                context=_context_around(pdf_text, match.start(), match.end()),
            )
        )
    violations.sort(key=lambda violation: violation.position)
    return violations


def validate_reading_order(pdf_text: str) -> ReadingOrderReport:
    """Heuristically check that the text reads in a single column.

    A single-column resume extracts as one line after
    another. A tab, or a run of three or more spaces
    inside a line, is the fingerprint of two columns
    extracted onto one line - the classic multi-column
    ATS failure. Empty text has no order to violate.
    """
    issues: list[str] = []
    for number, line in enumerate(pdf_text.splitlines(), start=1):
        if not line.strip():
            continue
        if _TAB.search(line):
            issues.append(
                f"line {number} contains a tab character; "
                "columns may have been merged into one line",
            )
        elif _WIDE_GAP.search(line):
            issues.append(
                f"line {number} has a wide internal gap; "
                "columns may have been merged into one line",
            )
    return ReadingOrderReport(valid=not issues, issues=tuple(issues))


def _extract_with_pypdf(pdf_bytes: bytes) -> str:
    """Per-page text via pypdf, joined with newlines."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _extract_with_pdftotext(pdf_bytes: bytes) -> str:
    """Text via poppler's `pdftotext`, or empty text if it is unavailable."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed literal command, no shell
            list(_PDFTOTEXT_ARGS),
            input=pdf_bytes,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        return ""
    if result.returncode != 0:
        return ""
    text = result.stdout.decode("utf-8", errors="replace")
    # pdftotext separates pages with form feeds, so a PDF
    # without a text layer still yields "\x0c". Collapse
    # that to the documented empty text: the caller
    # decides what empty means.
    return text if text.strip() else ""


def _phone_appears(phone: str | None, text: str) -> bool:
    """Whether the profile's phone number appears in the text.

    The literal form first; then the digit sequences, so
    spacing and punctuation differences between the
    profile and the rendered PDF do not hide a match.
    """
    if not phone:
        return False
    if phone.casefold() in text.casefold():
        return True
    digits = re.sub(r"\D", "", phone)
    if not digits:
        return False
    return digits in re.sub(r"\D", "", text)


def _linkedin_url(links: tuple[str, ...]) -> str | None:
    """The profile's LinkedIn URL, if it carries one."""
    for link in links:
        if "linkedin.com" in link.casefold():
            return link
    return None


def _linkedin_appears(url: str, text: str) -> bool:
    """Whether the LinkedIn URL appears in the text.

    The full URL first; then the host (without a `www.`
    prefix) plus path, so `https://www.linkedin.com/in/
    jane` matches a PDF that prints `linkedin.com/in/jane`.
    """
    haystack = text.casefold()
    if url.casefold() in haystack:
        return True
    parsed = urlsplit(url)
    host = parsed.netloc.casefold()
    if host.startswith("www."):
        host = host[4:]
    handle = f"{host}{parsed.path}".rstrip("/")
    return bool(handle) and handle.casefold() in haystack


def _dedupe_keywords(
    posting_keywords: list[str],
    *,
    normalize: bool,
) -> list[str]:
    """The keywords in order, without blanks or duplicates."""
    seen: set[str] = set()
    keywords: list[str] = []
    for keyword in posting_keywords:
        if not keyword.strip():
            continue
        key = _matching_text(keyword, normalize=normalize)
        if key in seen:
            continue
        seen.add(key)
        keywords.append(keyword)
    return keywords


def _matching_text(text: str, *, normalize: bool) -> str:
    """The form of `text` used for keyword matching."""
    if not normalize:
        return " ".join(text.split())
    normalized = unicodedata.normalize("NFC", text)
    normalized = (
        normalized.replace(_RIGHT_SINGLE_QUOTE, "'").replace(_EN_DASH, "-").replace(_EM_DASH, "--")
    )
    return " ".join(normalized.casefold().split())


def _contains_keyword(haystack: str, keyword: str) -> bool:
    """Whether `keyword` appears in `haystack` on word boundaries."""
    return re.search(rf"(?<!\w){re.escape(keyword)}(?!\w)", haystack) is not None


def _line_excerpt(text: str, start: int, end: int) -> str:
    """The line of `text` holding the range `[start, end)`."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    return text[line_start:line_end].strip()


def _context_around(text: str, start: int, end: int) -> str:
    """A whitespace-collapsed window around the range `[start, end)`."""
    window = text[max(0, start - _CONTEXT_RADIUS) : min(len(text), end + _CONTEXT_RADIUS)]
    return " ".join(window.split())


__all__ = [
    "ContactVerificationReport",
    "DateFieldViolation",
    "GarbledViolation",
    "KeywordCoverageReport",
    "ReadingOrderReport",
    "compute_keyword_coverage",
    "detect_garbled_output",
    "extract_pdf_text",
    "validate_reading_order",
    "verify_contact_details",
    "verify_date_fields_ascii",
]
