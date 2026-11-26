"""Owned resume lineage and immutable tailoring receipts using existing repositories."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from app.domain.common.ids import CandidateId, ResumeId
from app.domain.ports import Storage, UnitOfWork


@dataclass(frozen=True)
class ResumeHistoryItem:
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
    version_number: int | None = None


async def read_resume_history(
    *,
    uow: UnitOfWork,
    storage: Storage,
    candidate_id: CandidateId,
    resume_id: ResumeId,
) -> list[ResumeHistoryItem] | None:
    root = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
    if root is None:
        return None
    documents = await uow.repositories.resumes.list_for_candidate(candidate_id=candidate_id)
    children = defaultdict(list)
    for document in documents:
        children[document.parent_resume_id].append(document)
    pending = deque([root])
    seen = set()
    result = []
    while pending:
        document = pending.popleft()
        if document.id in seen:
            continue
        seen.add(document.id)
        pending.extend(children[document.id])
        result.append(
            ResumeHistoryItem(
                id=str(document.id),
                resume_id=str(document.id),
                entry_type="document",
                kind=document.kind.value,
                label=document.label or document.filename,
                parent_resume_id=str(document.parent_resume_id)
                if document.parent_resume_id
                else None,
                parent_version_id=None,
                created_at=document.uploaded_at,
                selectable=True,
                artifact_available=await storage.exists(
                    document.storage_object_id, owner=candidate_id
                ),
            )
        )
        versions = await uow.repositories.resumes.list_versions(
            resume_id=document.id, candidate_id=candidate_id
        )
        for version in versions:
            result.append(
                ResumeHistoryItem(
                    id=version.id,
                    resume_id=str(document.id),
                    entry_type="tailoring_version",
                    kind="TAILORING_RECEIPT",
                    label=f"Tailoring version {version.version_number}",
                    parent_resume_id=str(document.id),
                    parent_version_id=version.parent_version_id,
                    created_at=version.created_at,
                    selectable=False,
                    artifact_available=bool(
                        version.pdf_object_id
                        and await storage.exists(version.pdf_object_id, owner=candidate_id)
                    ),
                    version_number=version.version_number,
                )
            )
    return sorted(
        result, key=lambda item: (item.created_at or datetime.min.replace(tzinfo=UTC), item.id)
    )
