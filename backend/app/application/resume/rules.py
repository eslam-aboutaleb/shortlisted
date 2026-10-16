"""The rules the resume use cases share.

Three operations act on a resume the candidate already owns - replace the
file behind it, delete it - and they have to agree, because a rule that
lives in one write and not the other is not a rule. Two copies of the
derivations guard would let one action disturb a version the other still
protects; two copies of the storage accounting would free an object one
path still uses or keep one nothing references.

Each shared rule keeps its caller's own sentence where the sentence is
part of the answer: what the candidate is told to do next depends on
which action was refused. The message of a not-found lives in
`conflict.py`, beside the error itself.
"""

from __future__ import annotations

from app.application.resume.conflict import ResumeHasVersionsError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.ports import Storage, UnitOfWork


async def require_no_derivations(
    uow: UnitOfWork,
    *,
    resume_id: ResumeId,
    candidate_id: CandidateId,
    message: str,
) -> None:
    """Refuse while anything still derives from this resume.

    A variant's text is grounded in the bytes of the resume it was
    derived from, so disturbing the parent while the child still quotes
    it would present claims the candidate can no longer see the source
    of. Both the replace and the delete go through here, so neither can
    quietly learn to allow what the other still refuses.

    The sentence is the caller's, because what the candidate should do
    next is part of the refusal: the delete says to remove the versions
    first, the replace says that and then to bring the file back.
    """
    children = await uow.repositories.resumes.children(resume_id, candidate_id=candidate_id)
    if children:
        raise ResumeHasVersionsError(
            message,
            details={"resume_id": str(resume_id), "children": len(children)},
        )


async def release_object_if_unreferenced(
    *,
    uow: UnitOfWork,
    storage: Storage,
    candidate_id: CandidateId,
    object_id: str,
) -> None:
    """Free a stored object once no resume of the candidate points at it.

    Called after the commit that stopped pointing at it, never before.
    Unlinking the bytes first would make a rolled-back write
    unrecoverable: the row would go back to naming an object that no
    longer exists, which is the one state a candidate cannot walk back.
    Freeing after the commit leaves at worst a stale file on disk.

    A variant shares the original's object rather than copying it, so the
    bytes of a shared upload outlive any single row that pointed at them.
    An object that is not there is not a failure either: the end state is
    already reached, which is the same tolerance the retention sweep has.
    """
    if await uow.repositories.resumes.exists_by_storage_object(
        object_id, candidate_id=candidate_id
    ):
        return
    try:
        await storage.delete(object_id, owner=candidate_id)
    except FileNotFoundError:
        return


__all__ = ["release_object_if_unreferenced", "require_no_derivations"]
