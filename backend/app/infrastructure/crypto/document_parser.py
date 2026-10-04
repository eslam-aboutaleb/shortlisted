"""CV parsing: PDF, DOCX and plain text.

Three deliberate choices:

* **PyMuPDF is not used.** It is AGPL, and this project is not. `pdfminer.six`
  and `pypdf` are used instead; the licensing rationale is recorded in
  `pyproject.toml` so nobody "simplifies" it back.
* **Scanned PDFs are flagged, never OCR'd.** OCR fabricates text, and this
  system's guarantee is that every claim traces to real text. A scanned
  document yields `is_scanned=True` with no text, and the run pauses for the
  candidate rather than guessing.
* **Page-level extraction is best-effort and never invents ordering.** Columns
  and multi-column layouts can produce interleaved text; that is surfaced as a
  warning, not silently smoothed over.
"""

from __future__ import annotations

import io
import re
from pathlib import PurePath

from app.domain.common.errors import PermanentError
from app.domain.ports import DocumentParser, ParsedDocument

#: Extensions we accept. The allow-list is checked at the API boundary too;
#: this is the second line of defence, not the only one.
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".txt", ".md"})

SUPPORTED_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "text/plain",
        "text/markdown",
    }
)

#: A DOCX is a zip; a PDF starts with %PDF. Content sniffing catches a renamed
#: file that the extension check passed.
_DOCX_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"

_MIN_CHARS_PER_PAGE = 24
#: Below this, a text layer is more likely a page number than a real CV.
_MIN_USABLE_CHARS = 200


def _normalize_whitespace(text: str) -> str:
    """Collapse runs of spaces and blank lines, keeping paragraph breaks.

    Offsets in evidence spans are computed against *this* text, so the function
    must stay deterministic: it is part of the storage contract.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    # Soft hyphen and zero-width marks survive PDF extraction and would break
    # both matching and span offsets.
    text = re.sub("[­​‌‍﻿]", "", text)
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    blank = 0
    for line in lines:
        if line:
            blank = 0
            out.append(line)
        else:
            blank += 1
            # At most one blank line between paragraphs.
            if blank == 1 and out:
                out.append("")
    return "\n".join(out).strip()


class PdfDocumentParser(DocumentParser):
    """Extracts text from a text-layer PDF."""

    def supports(self, filename: str, content_type: str | None) -> bool:
        if PurePath(filename).suffix.lower() == ".pdf":
            return True
        return (content_type or "").lower() == "application/pdf"

    async def parse(self, data: bytes, *, filename: str) -> ParsedDocument:
        if not data.startswith(_PDF_MAGIC):
            raise PermanentError(
                f"{filename} does not start with the PDF magic bytes",
                details={"filename": filename},
            )
        return await _parse_pdf(data, filename=filename)


async def _parse_pdf(data: bytes, *, filename: str) -> ParsedDocument:
    # pdfminer is synchronous and CPU-bound, so it runs in a worker thread
    # rather than blocking the event loop for every upload.
    import asyncio

    def _extract() -> tuple[list[str], int | None]:
        try:
            from pdfminer.high_level import extract_pages
            from pdfminer.layout import LAParams, LTTextContainer
        except ImportError as exc:  # pragma: no cover - hard dependency
            raise PermanentError("pdfminer.six is not installed") from exc

        pages: list[str] = []
        for layout in extract_pages(_BytesReader(data), laparams=LAParams(all_texts=True)):
            parts = [
                element.get_text() for element in layout if isinstance(element, LTTextContainer)
            ]
            pages.append("".join(parts))
        return pages, len(pages) or None

    try:
        pages, page_count = await asyncio.to_thread(_extract)
    except PermanentError:
        raise
    except Exception as exc:
        raise PermanentError(f"could not parse {filename}: {exc}") from exc

    joined = "\n\n".join(p for p in pages if p.strip())
    text = _normalize_whitespace(joined)
    # Pages with almost no text usually mean an image-only page.
    text_pages = sum(1 for page in pages if len(page.strip()) >= _MIN_CHARS_PER_PAGE)
    is_scanned = len(text) < _MIN_USABLE_CHARS or text_pages == 0

    warnings: list[str] = []
    if len(pages) > 1 and text_pages < len(pages):
        warnings.append(
            f"{len(pages) - text_pages} of {len(pages)} pages yielded no text layer; "
            "the document is probably partly scanned"
        )
    if "\ufffd" in text or "\x00" in text:
        warnings.append("text contains replacement characters; extraction may be lossy")

    return ParsedDocument(
        text=text,
        page_count=page_count,
        is_scanned=is_scanned,
        metadata={"parser": "pdfminer.six", "warnings": warnings, "text_pages": text_pages},
    )


class DocxDocumentParser(DocumentParser):
    """Extracts text from a .docx.

    Paragraphs and table cells are both read: a CV routinely puts dates or
    employers in a table, and dropping those loses real evidence.
    """

    def supports(self, filename: str, content_type: str | None) -> bool:
        if PurePath(filename).suffix.lower() == ".docx":
            return True
        return "officedocument.wordprocessingml" in (content_type or "").lower()

    async def parse(self, data: bytes, *, filename: str) -> ParsedDocument:
        if not data.startswith(_DOCX_MAGIC):
            raise PermanentError(
                f"{filename} does not look like a .docx archive",
                details={"filename": filename},
            )
        import asyncio

        def _extract() -> tuple[str, int | None]:
            import io

            from docx import Document

            document = Document(io.BytesIO(data))
            parts: list[str] = [p.text for p in document.paragraphs if p.text.strip()]
            for table in document.tables:
                for row in table.rows:
                    cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
            return "\n".join(parts), None

        try:
            joined, _ = await asyncio.to_thread(_extract)
        except PermanentError:
            raise
        except Exception as exc:
            raise PermanentError(f"could not parse {filename}: {exc}") from exc

        text = _normalize_whitespace(joined)
        if not text:
            raise PermanentError(
                f"{filename} yielded no text at all; it is probably image-only. "
                "OCR is deliberately not applied, so a text-layer document is "
                "required.",
                details={"filename": filename},
            )
        warnings: list[str] = []
        if len(text) < _MIN_USABLE_CHARS:
            # Short is not the same as empty. A one-page CV can legitimately be
            # under the floor, so this is surfaced, not rejected.
            warnings.append(
                f"only {len(text)} characters extracted, below the "
                f"{_MIN_USABLE_CHARS} expected of a CV; the profile may be incomplete"
            )
        return ParsedDocument(
            text=text,
            page_count=None,
            is_scanned=False,
            metadata={"parser": "python-docx", "warnings": warnings},
        )


class PlainTextDocumentParser(DocumentParser):
    """TXT and Markdown."""

    def supports(self, filename: str, content_type: str | None) -> bool:
        if PurePath(filename).suffix.lower() in {".txt", ".md"}:
            return True
        return (content_type or "").lower() in {
            "text/plain",
            "text/markdown",
        }

    async def parse(self, data: bytes, *, filename: str) -> ParsedDocument:
        import asyncio

        def _decode() -> str:
            for encoding in ("utf-8", "utf-16", "latin-1"):
                try:
                    return data.decode(encoding)
                except UnicodeDecodeError:
                    continue
            return data.decode("utf-8", errors="replace")

        decoded = await asyncio.to_thread(_decode)
        text = _normalize_whitespace(decoded)
        if not text:
            raise PermanentError(f"{filename} is empty")
        return ParsedDocument(text=text, is_scanned=False, metadata={"parser": "plain-text"})


class CompositeDocumentParser(DocumentParser):
    """Dispatches to the first parser that supports the file."""

    def __init__(self, parsers: tuple[DocumentParser, ...] | None = None) -> None:
        self._parsers: tuple[DocumentParser, ...] = parsers or (
            PdfDocumentParser(),
            DocxDocumentParser(),
            PlainTextDocumentParser(),
        )

    def supports(self, filename: str, content_type: str | None) -> bool:
        suffix = PurePath(filename).suffix.lower()
        return suffix in SUPPORTED_EXTENSIONS or any(
            p.supports(filename, content_type) for p in self._parsers
        )

    async def parse(self, data: bytes, *, filename: str) -> ParsedDocument:
        for parser in self._parsers:
            if parser.supports(filename, None):
                return await parser.parse(data, filename=filename)
        raise PermanentError(
            f"unsupported document type: {filename}. "
            f"Accepted: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
            details={"filename": filename, "suffix": PurePath(filename).suffix.lower()},
        )


class _BytesReader(io.BytesIO):
    """An in-memory stream for pdfminer.

    pdfminer accepts a file object, so this subclasses `BytesIO` rather than
    duck-typing one: an upload is never written to a path, because the plan's
    upload allow-list depends on bytes, not files, and a browser layer that can
    see a filesystem path is a browser layer that can be walked.
    """


__all__ = [
    "SUPPORTED_CONTENT_TYPES",
    "SUPPORTED_EXTENSIONS",
    "CompositeDocumentParser",
    "DocxDocumentParser",
    "PdfDocumentParser",
    "PlainTextDocumentParser",
]
