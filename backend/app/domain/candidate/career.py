"""Career facts and the evidence that backs them.

This module carries the single most important rule in the system (spec
§16/§18): **the candidate's CV is the only source of truth.** A fact
is not a string, it is a string *plus* the exact passage it came from. An answer
that cannot be traced to a passage cannot be used in an application.

Two consequences are enforced here rather than left to callers:

* `CareerFact.evidence` is required and non-empty. A fact with no evidence is
  not constructible.
* `EvidenceSpan` records character offsets into the resume text, so a reviewer
  can be shown the source, not just a paraphrase.

EEO/sensitive properties are not modelled at all (spec §20). There is no
`Race`, `Gender`, `Age` or `Religion` field to populate, so no extraction
schema can leak one into an application.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum

from app.domain.candidate.profile import (
    PROFILE_SCHEMA_VERSION,
    Identity,
)
from app.domain.candidate.profile import (
    CandidateProfile as CanonicalCandidateProfile,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.domain.common.text_norm import DEFAULT_NORMALIZER, TextNormalizer
from app.domain.resume.resume import ResumeKind


#: Category weights. `EXPERIENCE` and `SKILL` are what applications ask about;
#: the rest answer education and logistics questions.
class FactCategory(StrEnum):
    EXPERIENCE = "experience"
    PROJECT = "project"
    SKILL = "skill"
    EDUCATION = "education"
    CERTIFICATION = "certification"
    LANGUAGE = "language"
    ACHIEVEMENT = "achievement"
    INDUSTRY = "industry"
    PORTFOLIO = "portfolio"


class FactOrigin(StrEnum):
    """Where a fact came from. Never "the model thought so"."""

    #: Extracted from the uploaded CV, with a verified evidence span.
    CV = "cv"
    #: Stated by the user in the UI or onboarding.
    USER = "user"
    #: Produced by the model *from* a CV fact. Its evidence points at the fact,
    #: never at the model.
    DERIVED = "derived"
    #: A placeholder value, e.g. "prefer not to answer" on an EEO question.
    DEFAULT = "default"


class EvidenceKind(StrEnum):
    CV_TEXT = "cv_text"
    CAREER_FACT = "career_fact"
    USER_INPUT = "user_input"
    JOB_DESCRIPTION = "job_description"


@dataclass(frozen=True, slots=True)
class EvidenceSpan:
    """An exact, addressable region of the resume text.

    Offsets are into the *normalized* resume text, which is what the extraction
    agent sees and what the reviewer is shown. `excerpt` is the substring, so a
    reader never has to trust the offsets alone.
    """

    source_id: str
    source_kind: EvidenceKind
    start: int
    end: int
    excerpt: str
    section: str | None = None

    def __post_init__(self) -> None:
        if self.start < 0 or self.end < self.start:
            raise PermanentError(
                f"invalid evidence span [{self.start}, {self.end})",
                details={"source_id": self.source_id},
            )
        if not self.excerpt.strip():
            raise PermanentError(
                "an evidence span must carry the text it points at",
                details={"source_id": self.source_id},
            )

    @property
    def length(self) -> int:
        return self.end - self.start

    def normalized(self) -> str:
        return DEFAULT_NORMALIZER.normalize(self.excerpt)

    def contains(self, text: str) -> bool:
        """Whether `text` appears in this span, ignoring case and whitespace.

        This is the deterministic half of truthfulness: a claim is supported
        only when its own words are present in the evidence.
        """
        return DEFAULT_NORMALIZER.normalize(text) in self.normalized()


@dataclass(frozen=True, slots=True)
class CareerFact:
    """A candidate claim with provenance and explicit application-use permission."""

    id: FactId
    candidate_id: CandidateId
    category: FactCategory
    title: str
    organization: str | None = None
    description: str | None = None
    started_on: date | None = None
    ended_on: date | None = None
    months_duration: int | None = None
    origin: FactOrigin = FactOrigin.CV
    confidence: float = 1.0
    evidence: tuple[EvidenceSpan, ...] = ()
    #: Facts that may be quoted in an application. A `DEFAULT` or low-confidence
    #: fact is not automatically disqualifying, but the flag makes the review
    #: screen able to surface it.
    allowed_for_application: bool = True
    is_current: bool = False

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise PermanentError("a career fact must have a title")
        if not 0.0 <= self.confidence <= 1.0:
            raise PermanentError(f"confidence must be in [0, 1], got {self.confidence}")
        if self.started_on and self.ended_on and self.ended_on < self.started_on:
            raise PermanentError(
                f"a role cannot end before it started: {self.started_on} -> {self.ended_on}",
                details={"title": self.title},
            )
        # The invariant that makes Phase 5 possible: no evidence, no fact.
        if self.origin is not FactOrigin.USER and not self.evidence:
            raise PermanentError(
                "a CV-derived fact must carry at least one evidence span",
                details={"category": self.category.value, "title": self.title},
            )

    # -- retrieval helpers -------------------------------------------------

    @property
    def is_dated(self) -> bool:
        return self.started_on is not None

    def keywords(self, normalizer: TextNormalizer | None = None) -> frozenset[str]:
        """Tokens usable for keyword matching against a job description."""
        norm = normalizer or DEFAULT_NORMALIZER
        text = " ".join(filter(None, (self.title, self.organization, self.description)))
        return frozenset(norm.tokens(text))

    def supports(self, claim: str) -> bool:
        """Whether any evidence span contains `claim`.

        Deterministic, not semantic. A semantic check belongs to the advisory
        LLM verifier; this is the authoritative gate.
        """
        return any(span.contains(claim) for span in self.evidence)

    def to_retrieval_chunk(self, *, score: float = 1.0) -> RetrievedFact:
        return RetrievedFact(
            fact_id=self.id,
            category=self.category,
            title=self.title,
            organization=self.organization,
            description=self.description,
            months_duration=self.months_duration,
            origin=self.origin,
            confidence=self.confidence,
            score=score,
            evidence=self.evidence,
        )


@dataclass(frozen=True, slots=True)
class RetrievedFact:
    """A fact selected for a prompt, with its provenance intact."""

    fact_id: FactId
    category: FactCategory
    title: str
    organization: str | None
    description: str | None
    months_duration: int | None
    origin: FactOrigin
    confidence: float
    score: float
    evidence: tuple[EvidenceSpan, ...] = ()

    @property
    def label(self) -> str:
        """A one-line form for display next to a generated answer."""
        base = self.title if not self.organization else f"{self.title} @ {self.organization}"
        return base


@dataclass(frozen=True, slots=True)
class EducationRecord:
    degree: str | None = None
    field_of_study: str | None = None
    institution: str | None = None
    started_on: date | None = None
    ended_on: date | None = None
    evidence: tuple[EvidenceSpan, ...] = ()

    def __post_init__(self) -> None:
        if not self.evidence:
            raise PermanentError("an education record must carry evidence")

    @property
    def label(self) -> str:
        parts = [p for p in (self.degree, self.field_of_study, self.institution) if p]
        return " - ".join(parts) if parts else "Education"


@dataclass(frozen=True, slots=True)
class CandidateProfile:
    """The structured profile extracted from the CV.

    Deliberately has no demographic fields. Spec §20 forbids inferring race,
    religion, gender, disability, veteran status, marital status, age or sexual
    orientation, so there is nowhere to put one even by accident.
    """

    candidate_id: CandidateId
    full_name: str
    email: str
    phone: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    headline: str | None = None
    summary: str | None = None
    links: tuple[str, ...] = ()
    original_resume_id: ResumeId | None = None
    extracted_at: datetime | None = None
    source_content_hash: str | None = None

    def __post_init__(self) -> None:
        if not self.full_name.strip():
            raise PermanentError("a profile must have a name")
        if "@" not in self.email:
            raise PermanentError(f"a profile must have a usable email, got {self.email!r}")

    def initials(self) -> tuple[str | None, str]:
        """Best-effort split for first/last name fields.

        A name that does not split cleanly yields `(None, full_name)` rather than
        a guess: an ATS that wants two fields is better served by a value the
        candidate can correct than one we invented.
        """
        parts = self.full_name.split()
        if len(parts) >= 2:
            return (parts[0], " ".join(parts[1:]))
        return (None, self.full_name)


@dataclass(frozen=True, slots=True)
class ResumeDocument:
    """An uploaded CV, parsed and immutable.

    The row is both the parsed document and the
    variant identity (§2.4.1): `label` is the name
    the candidate gave a derivation, `kind` says
    how the document relates to the upload, and
    `parent_resume_id` is the one-level chain back
    to the original. An upload is an `ORIGINAL`
    and has neither a label nor a parent; only a
    derivation carries them.
    """

    id: ResumeId
    candidate_id: CandidateId
    filename: str
    content_type: str
    content_hash: str
    storage_object_id: str
    size_bytes: int
    text: str
    label: str = ""
    kind: ResumeKind = ResumeKind.ORIGINAL
    parent_resume_id: ResumeId | None = None
    is_scanned: bool = False
    page_count: int | None = None
    uploaded_at: datetime | None = None
    #: Why the last profile-extraction run for this document failed,
    #: `None` when it has not. The worker writes it; a successful
    #: extraction clears it. A poll that only watches for the profile
    #: would otherwise wait out its timeout on a failure that was
    #: already known server-side.
    extraction_error: str | None = None
    extraction_failed_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.is_scanned and not self.text.strip():
            raise PermanentError(
                "a scanned CV has no text layer, so it cannot be "
                "grounded in text. OCR is deliberately not applied.",
                details={"resume_id": self.id},
            )
        if self.kind is ResumeKind.ORIGINAL:
            if self.parent_resume_id is not None:
                raise PermanentError(
                    "an original resume document has no parent",
                    details={"resume_id": self.id},
                )
            return
        if self.parent_resume_id is None:
            raise PermanentError(
                "a derived resume document must have a parent",
                details={"resume_id": self.id, "kind": self.kind.value},
            )
        if not self.label.strip():
            raise PermanentError(
                "a derived resume document must have a label",
                details={"resume_id": self.id, "kind": self.kind.value},
            )

    @property
    def is_original(self) -> bool:
        """Whether this is the candidate's upload, not a derivation.

        Derived from `kind`, so the persisted column and the
        variant identity can never disagree.
        """
        return self.kind is ResumeKind.ORIGINAL


@dataclass(frozen=True, slots=True)
class CareerKnowledgeBase:
    """The retrieval surface the answer engine queries.

    Assembled per question; never the whole CV. Spec §18: "do not simply put the
    entire CV in every LLM prompt".
    """

    candidate_id: CandidateId
    facts: tuple[CareerFact, ...] = ()
    education: tuple[EducationRecord, ...] = ()
    profile: CandidateProfile | None = None

    def __post_init__(self) -> None:
        # Review exclusions are permissions, not ranking hints. Retain the
        # records in repositories/UI, but never offer them as answer evidence.
        object.__setattr__(self, "facts", tuple(f for f in self.facts if f.allowed_for_application))

    def __len__(self) -> int:
        return len(self.facts)

    def by_category(self, category: FactCategory) -> tuple[CareerFact, ...]:
        return tuple(f for f in self.facts if f.category is category)

    def total_months(self, *, category: FactCategory | None = None) -> int:
        """Sum of dated durations, for a "years of X" question.

        Overlapping roles are not double counted here: the caller that cares
        about overlap uses the union, because two concurrent roles are not two
        years of extra experience.
        """
        relevant = self.facts if category is None else self.by_category(category)
        return sum(f.months_duration or 0 for f in relevant)

    def answerable(self, claim: str) -> tuple[CareerFact, ...]:
        """Facts whose evidence actually contains `claim`."""
        return tuple(f for f in self.facts if f.supports(claim))

    def citations_for(self, claim: str) -> tuple[EvidenceSpan, ...]:
        """Deduplicated evidence spans supporting `claim`."""
        seen: dict[str, EvidenceSpan] = {}
        for fact in self.answerable(claim):
            for span in fact.evidence:
                seen.setdefault(f"{span.source_id}:{span.start}:{span.end}", span)
        return tuple(seen.values())


@dataclass(slots=True)
class ProfileExtraction:
    """The raw result of one extraction pass, before validation."""

    profile: CandidateProfile
    facts: list[CareerFact] = field(default_factory=list)
    education: list[EducationRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def migrate_career_profile_to_candidate_profile(
    profile: CandidateProfile,
    *,
    version: int = PROFILE_SCHEMA_VERSION,
    updated_at: datetime | None = None,
) -> CanonicalCandidateProfile:
    """Migrate an extraction-result profile to the canonical schema.

    The extraction profile (this module's `CandidateProfile`) carries
    only identity facts; the canonical schema (Plan 30) is the full
    aggregate. This helper maps what exists and leaves the rest empty
    rather than inventing it: a canonical profile built from an
    extraction is honest about what the CV actually stated.

    `links` are classified by host into `linkedin_url`/`github_url`;
    a link that is neither stays out, because guessing a link's
    purpose would fabricate a claim. `updated_at` defaults to the
    extraction timestamp, so the canonical row never claims to be
    newer than its source.
    """
    linkedin_url = ""
    github_url = ""
    for link in profile.links:
        folded = link.strip().lower()
        if "linkedin.com" in folded:
            linkedin_url = linkedin_url or link
        elif "github.com" in folded:
            github_url = github_url or link
    location_parts = (profile.location_city, profile.location_country)
    return CanonicalCandidateProfile(
        version=version,
        updated_at=updated_at or profile.extracted_at,
        identity=Identity(
            name=profile.full_name,
            location=", ".join(part for part in location_parts if part),
            phone=profile.phone or "",
            email=profile.email,
            linkedin_url=linkedin_url,
            github_url=github_url,
        ),
    )


__all__ = [
    "CandidateProfile",
    "CareerFact",
    "CareerKnowledgeBase",
    "EducationRecord",
    "EvidenceKind",
    "EvidenceSpan",
    "FactCategory",
    "FactOrigin",
    "ProfileExtraction",
    "ResumeDocument",
    "RetrievedFact",
    "migrate_career_profile_to_candidate_profile",
]
