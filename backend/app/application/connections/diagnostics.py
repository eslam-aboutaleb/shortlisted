"""Read-only selected-CV proof; health observations never create permissions."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from app.application.connections.effective import require_service
from app.application.resume.conflict import ResumeNotFoundError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.connections.capability import ServiceType
from app.domain.ports import DocumentParser, Storage, UnitOfWork


async def check_selected_cv(
    *,
    owner: CandidateId,
    resume_id: ResumeId,
    expected_fields: list[str],
    uow: UnitOfWork,
    storage: Storage,
    parser: DocumentParser,
) -> bool:
    """Reparse owned immutable bytes and corroborate explicitly supplied fields.

    Neither CV text nor the user's field values belong in diagnostic records.
    The result attests only to this selected document, never to ATS operations.
    """
    await require_service(uow, str(owner), ServiceType.CV_PARSER)
    document = await uow.repositories.resumes.get(resume_id, candidate_id=owner)
    if document is None:
        raise ResumeNotFoundError.for_resume(resume_id)
    data = await storage.get(document.storage_object_id, owner=owner)
    if sha256(data).hexdigest() != document.content_hash:
        return False
    parsed = await parser.parse(data, filename=document.filename)
    await require_service(uow, str(owner), ServiceType.CV_PARSER)
    text = " ".join(parsed.text.split()).casefold()
    return (
        not parsed.is_scanned
        and bool(text)
        and all(" ".join(field.split()).casefold() in text for field in expected_fields)
    )


@dataclass(frozen=True)
class BrowserProbeResult:
    success: bool
    inspected_fields: int
    filled_fields: int
    submission_attempts: int
    external_requests: int


class FunctionalBrowserProbe(Protocol):
    async def run(self, *, authorize: Callable[[], Awaitable[None]]) -> BrowserProbeResult: ...
