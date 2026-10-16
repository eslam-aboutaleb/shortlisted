"""Use case: delete a resume, and its stored bytes when nothing else needs them.

A resume is removed only when nothing still depends on it. A derivation
carries text grounded in its parent, so a resume with children is refused
until those are deleted first: silently keeping a child after its parent
is gone would present claims the candidate can no longer see the source
of.

The stored object is shared - a variant points at the original's bytes
rather than a copy - so it is removed from storage only once the last
resume that references it is gone, and only after the row's deletion has
committed: the row is the part that must be durable, the object is the
part that can be reaped later.
"""

from __future__ import annotations

from app.application.resume.conflict import ResumeNotFoundError
from app.application.resume.rules import (
    release_object_if_unreferenced,
    require_no_derivations,
)
from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.ports import Storage, UnitOfWork


async def delete_resume(
    *,
    uow: UnitOfWork,
    storage: Storage,
    candidate_id: CandidateId,
    resume_id: ResumeId,
) -> None:
    """Delete the row, then free the bytes nothing else references.

    Every lookup is scoped to the candidate, so one candidate's id can
    neither see nor remove another's resume.

    The order is the whole safety argument. The row deletion is committed
    first, because a resume that survives a failed commit while its object
    was already unlinked is unrecoverable: the candidate lists a document
    they can no longer open, and nothing in the system can rebuild the
    bytes. Freeing the object afterwards is best-effort instead, because
    an object left on disk when its row is gone is a stale file, not a lost
    one - the same trade the retention sweep makes when it tolerates a
    missing object. `release_object_if_unreferenced` is where that
    accounting lives, shared with the replace path so the two can never
    disagree about what may be freed.
    """
    document: ResumeDocument | None = await uow.repositories.resumes.get(
        resume_id, candidate_id=candidate_id
    )
    if document is None:
        raise ResumeNotFoundError.for_resume(resume_id)
    await require_no_derivations(
        uow,
        resume_id=resume_id,
        candidate_id=candidate_id,
        message="delete the versions made from this resume first",
    )

    storage_object_id = document.storage_object_id
    await uow.repositories.resumes.delete(resume_id, candidate_id=candidate_id)
    await uow.commit()
    # A variant of another resume - of the one just removed, most often -
    # still points at these bytes, in which case the object stays.
    await release_object_if_unreferenced(
        uow=uow, storage=storage, candidate_id=candidate_id, object_id=storage_object_id
    )


__all__ = ["delete_resume"]
