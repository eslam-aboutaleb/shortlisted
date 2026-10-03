"""Response models for the resumes API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ResumeResponse(BaseModel):
    """A stored resume, as returned by `POST /api/resumes`.

    Deliberately excludes the extracted text: the caller just uploaded
    it, and echoing a whole CV back through a response is how large
    payloads and untrusted text travel further than they should.
    """

    id: str
    filename: str
    content_type: str
    content_hash: str
    size_bytes: int
    is_scanned: bool = False
    page_count: int | None = None
    warnings: list[str] = Field(default_factory=list)
    already_stored: bool = False


__all__ = ["ResumeResponse"]
