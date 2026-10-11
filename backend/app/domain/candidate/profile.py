"""The canonical candidate profile schema.

This is the single, versioned shape every part of the system reads
and writes: extraction normalises into it, the dashboard renders
from it, applications are built from it. Two rules keep it honest:

* **It is a record, not a validator.** The dataclasses accept what
  they are given; `validation.validate_profile` is the gate that
  reports what is missing or inconsistent. A schema that raised on
  construction could not represent a half-filled profile, and a
  half-filled profile is the normal state during onboarding.
* **It serialises losslessly.** `to_dict`/`from_dict` round-trip
  through JSON with no information lost, so a profile can be
  stored, cached and replayed without a second schema.

The schema deliberately carries no EEO/sensitive fields (spec §20):
there is nowhere for race, religion, gender, age or marital status
to live, so none can leak into an application.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal, Self, cast

from app.domain.common.errors import PermanentError

#: Bump when the schema changes. Stored on every profile so a
#: migration can re-run on rows written by an older version.
PROFILE_SCHEMA_VERSION: Final[int] = 1

#: Employment status, as stated by the candidate. Never inferred:
#: a model or an ATS guessing employment status would be fabricating
#: a fact about a person.
EmploymentStatus = Literal[
    "employed",
    "unemployed",
    "student",
    "contract",
    "notice_period",
]

_EMPLOYMENT_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "employed",
        "unemployed",
        "student",
        "contract",
        "notice_period",
    }
)


def _string_tuple(value: object) -> tuple[str, ...]:
    """Coerce a serialised sequence back to a tuple of strings."""
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item) for item in value)


def _optional_datetime(value: object) -> datetime | None:
    """Parse a serialised timestamp, tolerating absence."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _optional_int(value: object) -> int | None:
    """Parse a serialised integer, tolerating absence."""
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    return int(str(value))


def _nested_mapping(value: object) -> Mapping[str, object]:
    """Treat a serialised nested object as a mapping, if it is one."""
    return value if isinstance(value, Mapping) else {}


def _nested_iterable(value: object) -> tuple[object, ...]:
    """Treat a serialised nested list as a tuple, if it is one."""
    return tuple(value) if isinstance(value, (list, tuple)) else ()


@dataclass(frozen=True, slots=True)
class Identity:
    """Who the candidate is, in their own words.

    `status` is stated, never inferred. `constraints` carries the
    candidate's own limits ("remote-only", "no relocation"), which
    application planning must respect rather than optimise away.
    """

    name: str = ""
    location: str = ""
    phone: str = ""
    email: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    status: EmploymentStatus = "employed"
    constraints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in _EMPLOYMENT_STATUSES:
            raise PermanentError(
                f"unknown employment status {self.status!r}",
                details={"status": self.status},
            )

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "location": self.location,
            "phone": self.phone,
            "email": self.email,
            "linkedin_url": self.linkedin_url,
            "github_url": self.github_url,
            "status": self.status,
            "constraints": list(self.constraints),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            name=str(data.get("name", "") or ""),
            location=str(data.get("location", "") or ""),
            phone=str(data.get("phone", "") or ""),
            email=str(data.get("email", "") or ""),
            linkedin_url=str(data.get("linkedin_url", "") or ""),
            github_url=str(data.get("github_url", "") or ""),
            status=cast(
                EmploymentStatus,
                str(data.get("status", "employed") or "employed"),
            ),
            constraints=_string_tuple(data.get("constraints")),
        )


@dataclass(frozen=True, slots=True)
class LanguageEntry:
    """One language and the candidate's level in it.

    `level` is either a CEFR band (A1-C2) or a plain English word
    ("fluent", "native"). Both are accepted because candidates state
    both, and normalising one into the other would invent precision
    the candidate never claimed.
    """

    language: str = ""
    level: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "language": self.language,
            "level": self.level,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            language=str(data.get("language", "") or ""),
            level=str(data.get("level", "") or ""),
            notes=str(data.get("notes", "") or ""),
        )


@dataclass(frozen=True, slots=True)
class EducationEntry:
    """One education period.

    `period` is free text ("2018-2022", "Fall 2020") because the
    source states it in many forms. An entry still in progress sets
    `in_progress` and should carry `expected_completion`; the
    validator warns when it does not.
    """

    degree: str = ""
    period: str = ""
    institution: str = ""
    key_topics: tuple[str, ...] = ()
    in_progress: bool = False
    expected_completion: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "degree": self.degree,
            "period": self.period,
            "institution": self.institution,
            "key_topics": list(self.key_topics),
            "in_progress": self.in_progress,
            "expected_completion": self.expected_completion,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            degree=str(data.get("degree", "") or ""),
            period=str(data.get("period", "") or ""),
            institution=str(data.get("institution", "") or ""),
            key_topics=_string_tuple(data.get("key_topics")),
            in_progress=bool(data.get("in_progress", False)),
            expected_completion=(
                str(data["expected_completion"])
                if data.get("expected_completion") is not None
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class ExperienceEntry:
    """One role, as the candidate described it.

    `achievements` are the candidate's own claims; they are the
    text a reviewer can match against evidence. `project_phases`
    records the phases of a project the role covered ("design",
    "delivery"), which is what a job asking for "end-to-end
    experience" is actually asking about.
    """

    title: str = ""
    company: str = ""
    period: str = ""
    location: str = ""
    achievements: tuple[str, ...] = ()
    project_phases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "company": self.company,
            "period": self.period,
            "location": self.location,
            "achievements": list(self.achievements),
            "project_phases": list(self.project_phases),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            title=str(data.get("title", "") or ""),
            company=str(data.get("company", "") or ""),
            period=str(data.get("period", "") or ""),
            location=str(data.get("location", "") or ""),
            achievements=_string_tuple(data.get("achievements")),
            project_phases=_string_tuple(data.get("project_phases")),
        )


@dataclass(frozen=True, slots=True)
class ProjectEntry:
    """One project the candidate wants credited."""

    name: str = ""
    description: str = ""
    role: str = ""
    period: str = ""
    technologies: tuple[str, ...] = ()
    url: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "role": self.role,
            "period": self.period,
            "technologies": list(self.technologies),
            "url": self.url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            name=str(data.get("name", "") or ""),
            description=str(data.get("description", "") or ""),
            role=str(data.get("role", "") or ""),
            period=str(data.get("period", "") or ""),
            technologies=_string_tuple(data.get("technologies")),
            url=str(data.get("url", "") or ""),
        )


@dataclass(frozen=True, slots=True)
class TechnicalSkills:
    """The candidate's technical skills, in three buckets.

    `programming_ml` covers languages and ML/AI; `domain_expertise`
    covers subject-matter knowledge; `software_tools` covers tools
    of the trade. The buckets stay separate because a job asking
    for "Python" must not match a CV that only lists "Jira".
    """

    programming_ml: tuple[str, ...] = ()
    domain_expertise: tuple[str, ...] = ()
    software_tools: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "programming_ml": list(self.programming_ml),
            "domain_expertise": list(self.domain_expertise),
            "software_tools": list(self.software_tools),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            programming_ml=_string_tuple(data.get("programming_ml")),
            domain_expertise=_string_tuple(data.get("domain_expertise")),
            software_tools=_string_tuple(data.get("software_tools")),
        )


@dataclass(frozen=True, slots=True)
class PublicationEntry:
    """One publication. `authors` excludes the candidate only if
    the source does; the candidate's own name is kept when stated."""

    authors: tuple[str, ...] = ()
    year: int | None = None
    title: str = ""
    journal: str = ""
    doi_url: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "authors": list(self.authors),
            "year": self.year,
            "title": self.title,
            "journal": self.journal,
            "doi_url": self.doi_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            authors=_string_tuple(data.get("authors")),
            year=_optional_int(data.get("year")),
            title=str(data.get("title", "") or ""),
            journal=str(data.get("journal", "") or ""),
            doi_url=str(data.get("doi_url", "") or ""),
        )


@dataclass(frozen=True, slots=True)
class AwardEntry:
    """One award or honour."""

    name: str = ""
    event: str = ""
    year: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "event": self.event,
            "year": self.year,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            name=str(data.get("name", "") or ""),
            event=str(data.get("event", "") or ""),
            year=_optional_int(data.get("year")),
        )


@dataclass(frozen=True, slots=True)
class ReferenceEntry:
    """One professional reference. Included only with the
    candidate's consent; the validator never invents one."""

    name: str = ""
    title: str = ""
    company: str = ""
    email: str = ""
    phone: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "title": self.title,
            "company": self.company,
            "email": self.email,
            "phone": self.phone,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        return cls(
            name=str(data.get("name", "") or ""),
            title=str(data.get("title", "") or ""),
            company=str(data.get("company", "") or ""),
            email=str(data.get("email", "") or ""),
            phone=str(data.get("phone", "") or ""),
        )


@dataclass(frozen=True, slots=True)
class CandidateProfile:
    """The canonical, versioned candidate profile aggregate.

    Every consumer reads this shape: extraction writes it, the
    dashboard renders it, applications are built from it. Sections
    the candidate has not filled are empty tuples, never `None`,
    so consumers can iterate without null checks. `version` is the
    schema version, not a revision counter: it changes only when
    the schema itself changes.
    """

    version: int = PROFILE_SCHEMA_VERSION
    updated_at: datetime | None = None
    identity: Identity = field(default_factory=Identity)
    languages: tuple[LanguageEntry, ...] = ()
    education: tuple[EducationEntry, ...] = ()
    experience: tuple[ExperienceEntry, ...] = ()
    projects: tuple[ProjectEntry, ...] = ()
    technical_skills: TechnicalSkills = field(default_factory=TechnicalSkills)
    publications: tuple[PublicationEntry, ...] = ()
    awards: tuple[AwardEntry, ...] = ()
    references: tuple[ReferenceEntry, ...] = ()
    behavioral_profile_id: str | None = None
    writing_style_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "identity": self.identity.to_dict(),
            "languages": [entry.to_dict() for entry in self.languages],
            "education": [entry.to_dict() for entry in self.education],
            "experience": [entry.to_dict() for entry in self.experience],
            "projects": [entry.to_dict() for entry in self.projects],
            "technical_skills": self.technical_skills.to_dict(),
            "publications": [entry.to_dict() for entry in self.publications],
            "awards": [entry.to_dict() for entry in self.awards],
            "references": [entry.to_dict() for entry in self.references],
            "behavioral_profile_id": self.behavioral_profile_id,
            "writing_style_id": self.writing_style_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Self:
        version_value = data.get("version", PROFILE_SCHEMA_VERSION)
        return cls(
            version=(version_value if isinstance(version_value, int) else PROFILE_SCHEMA_VERSION),
            updated_at=_optional_datetime(data.get("updated_at")),
            identity=Identity.from_dict(_nested_mapping(data.get("identity"))),
            languages=tuple(
                LanguageEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("languages"))
            ),
            education=tuple(
                EducationEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("education"))
            ),
            experience=tuple(
                ExperienceEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("experience"))
            ),
            projects=tuple(
                ProjectEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("projects"))
            ),
            technical_skills=TechnicalSkills.from_dict(
                _nested_mapping(data.get("technical_skills"))
            ),
            publications=tuple(
                PublicationEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("publications"))
            ),
            awards=tuple(
                AwardEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("awards"))
            ),
            references=tuple(
                ReferenceEntry.from_dict(_nested_mapping(item))
                for item in _nested_iterable(data.get("references"))
            ),
            behavioral_profile_id=(
                str(data["behavioral_profile_id"])
                if data.get("behavioral_profile_id") is not None
                else None
            ),
            writing_style_id=(
                str(data["writing_style_id"]) if data.get("writing_style_id") is not None else None
            ),
        )


__all__ = [
    "PROFILE_SCHEMA_VERSION",
    "AwardEntry",
    "CandidateProfile",
    "EducationEntry",
    "EmploymentStatus",
    "ExperienceEntry",
    "Identity",
    "LanguageEntry",
    "ProjectEntry",
    "PublicationEntry",
    "ReferenceEntry",
    "TechnicalSkills",
]
