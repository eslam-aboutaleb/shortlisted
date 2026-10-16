"""The resume conflict errors the HTTP layer answers 409 with.

A resume action can be refused because something still depends on the
document the candidate asked to change. That is a conflict, not a
malformed request: the file was acceptable, the id exists, and the
action would succeed once the dependency is gone. Letting the plain
`PermanentError` map it to a 422 would tell the candidate their file
was wrong when the truth is that a derivation still quotes it.

Each refusal carries its own `code`, so the UI can say what to remove
next rather than re-deriving it from the sentence. The unsupported-format
refusal stays a plain `PermanentError`, because that one is a 422 a
candidate can act on directly.

`ResumeNotFoundError` is the other side: the row is not the candidate's,
and nothing they do to this request changes that. It exists so the router
can answer a 404 without reading the row twice.
"""

from __future__ import annotations

from app.domain.common.errors import PermanentError
from app.domain.common.ids import ResumeId


class ResumeNotFoundError(PermanentError):
    """The resume asked for is not the candidate's.

    Not a conflict, and not the caller's mistake: the id may not exist or
    may belong to someone else, and the two are indistinguishable from
    outside. Kept distinct from `PermanentError` so the HTTP layer answers
    it with the same 404 wording every scoped read uses, rather than the
    422 a `PermanentError` maps to - and so the route can stop
    pre-reading the row only to have the use case read it again.
    """

    code = "resume_not_found"

    @classmethod
    def for_resume(cls, resume_id: ResumeId) -> ResumeNotFoundError:
        """The one place the sentence is written.

        Three refusals say it: the use case that replaces a file, the use
        case that deletes one, and the route that reads the stored bytes.
        The HTTP layer answers all three with the same 404, so the wording
        lives beside the error rather than being restated wherever a row
        comes back missing - a sentence in three files is a sentence that
        drifts.
        """
        return cls(
            f"no resume {resume_id!r} for this candidate",
            details={"resume_id": str(resume_id)},
        )


class ResumeConflictError(PermanentError):
    """A resume action refused because something still depends on the document.

    A 409, not the 422 a plain `PermanentError` maps to: the request is
    well-formed and could succeed later, once the candidate removes what is
    in the way. `code` carries which dependency it was, so the UI can say
    what to delete rather than re-deriving it from a sentence.
    """

    code = "resume_conflict"


class ResumeHasVersionsError(ResumeConflictError):
    """A resume that still has derivations made from it.

    A variant's text is grounded in the parent's bytes, so removing or
    replacing the file underneath it would leave claims the candidate can
    no longer see the source of. Deleting the derivations first is the
    only way through, and both the replace and the delete say so.
    """

    code = "resume_has_versions"


class ResumeNotReplaceableError(ResumeConflictError):
    """A resume whose bytes are the agent's output, not the candidate's.

    A tailored resume's text is what the agent produced for one job
    description, so pointing it at a different file would make its text
    and its bytes disagree. The original is what gets replaced.
    """

    code = "resume_not_replaceable"


class ResumeDuplicateBytesError(ResumeConflictError):
    """Another resume of this candidate already stores these bytes.

    The per-candidate content hash is unique, so a replacement that
    collides would either overwrite someone else's document or fail on
    the database constraint. It is named here instead.
    """

    code = "resume_duplicate_bytes"


__all__ = [
    "ResumeConflictError",
    "ResumeDuplicateBytesError",
    "ResumeHasVersionsError",
    "ResumeNotFoundError",
    "ResumeNotReplaceableError",
]
