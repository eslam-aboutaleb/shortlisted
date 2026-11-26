"""Response models for the resumes API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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


class ResumeHistoryItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    resume_id: str
    entry_type: Literal["document", "tailoring_version"]
    kind: str
    label: str
    parent_resume_id: str | None
    parent_version_id: str | None
    created_at: datetime | None
    selectable: bool
    artifact_available: bool
    version_number: int | None
