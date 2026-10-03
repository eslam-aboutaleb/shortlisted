"""The resume selection layer (master plan §2.4.1).

`ResumeDocument` (in `app.domain.candidate.career`) is the parsed,
immutable upload. A `Resume` is the layer *above* it: the candidate's
choice about which text to send where. The original upload is frozen
forever; every other resume is a one-level derivation of it, linked
by `parent_resume_id` so the selection screen can show the chain.

The full text is deliberately not duplicated here: `file_ref` points
at the stored object and `content_hash` identifies the content, so a
re-derivation of the same text is detectable without storing it twice.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId


class ResumeKind(StrEnum):
    """How a resume relates to the candidate's original upload."""

    #: The uploaded CV itself. Immutable by construction.
    ORIGINAL = "original"
    #: A re-formatting or re-structuring of the original.
    VARIANT = "variant"
    #: A version adjusted for one job description.
    TAILORED = "tailored"


@dataclass(frozen=True, slots=True)
class Resume:
    """One selectable resume: a label, a kind, and a parent linkage.

    Selection never needs the full text, so none is stored here; the
    text stays in storage behind `file_ref`. What selection does need
    is the label the candidate gave the resume, its kind, and where it
    came from.
    """

    id: ResumeId
    candidate_id: CandidateId
    label: str
    kind: ResumeKind
    file_ref: str
    content_hash: str
    parent_resume_id: ResumeId | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.label.strip():
            raise PermanentError(
                "a resume must have a non-empty label",
                details={"resume_id": self.id},
            )
        if not self.content_hash.strip():
            raise PermanentError(
                "a resume must have a non-empty content hash",
                details={"resume_id": self.id},
            )
        if not self.file_ref.strip():
            raise PermanentError(
                "a resume must reference a stored file",
                details={"resume_id": self.id},
            )
        if self.kind is ResumeKind.ORIGINAL:
            if self.parent_resume_id is not None:
                raise PermanentError(
                    "an original resume has no parent",
                    details={
                        "resume_id": self.id,
                        "parent_resume_id": self.parent_resume_id,
                    },
                )
        elif self.parent_resume_id is None:
            raise PermanentError(
                "a variant or tailored resume must have a parent",
                details={"resume_id": self.id, "kind": self.kind.value},
            )

    @property
    def is_original(self) -> bool:
        """Whether this is the candidate's upload, not a derivation."""
        return self.kind is ResumeKind.ORIGINAL

    def derive(
        self,
        *,
        id: ResumeId,
        label: str,
        file_ref: str,
        content_hash: str,
        kind: ResumeKind = ResumeKind.VARIANT,
        created_at: datetime | None = None,
    ) -> Resume:
        """Return a new resume derived from this one.

        Only an ORIGINAL may be derived from. The chain is exactly one
        level deep — original, then variant or tailored — because the
        selection screen offers "the CV, or a version of the CV", not
        "a version of a version". Deriving from a derived resume would
        break that chain, so it is a `PermanentError`.
        """
        if self.kind is not ResumeKind.ORIGINAL:
            raise PermanentError(
                "only an original resume can be derived from",
                details={"resume_id": self.id, "kind": self.kind.value},
            )
        if kind is ResumeKind.ORIGINAL:
            raise PermanentError(
                "a derived resume cannot be an original",
                details={"resume_id": id},
            )
        return Resume(
            id=id,
            candidate_id=self.candidate_id,
            label=label,
            kind=kind,
            file_ref=file_ref,
            content_hash=content_hash,
            parent_resume_id=self.id,
            created_at=created_at,
        )

    def update(
        self,
        *,
        label: str | None = None,
        file_ref: str | None = None,
        content_hash: str | None = None,
    ) -> Resume:
        """Return a copy with the mutable fields replaced.

        An ORIGINAL is immutable: it is the candidate's upload, and
        only a derivation may change. The frozen dataclass already
        refuses in-place mutation; this is the explicit, classified
        refusal the domain error taxonomy requires.
        """
        if self.kind is ResumeKind.ORIGINAL:
            raise PermanentError(
                "an original resume is immutable",
                details={"resume_id": self.id},
            )
        return replace(
            self,
            label=label if label is not None else self.label,
            file_ref=file_ref if file_ref is not None else self.file_ref,
            content_hash=content_hash if content_hash is not None else self.content_hash,
        )


__all__ = ["Resume", "ResumeKind"]
