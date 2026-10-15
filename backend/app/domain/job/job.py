"""The normalized `Job` entity (spec §12).

One source-agnostic model for every posting, whatever
delivered it. The entity is a frozen value object: identity
is the `id` plus the `fingerprint`, and every collection is
a tuple so two jobs built from the same posting compare
equal no matter which source delivered them.

The constructor is total: it never raises on missing data.
Unknown classifications are the `UNKNOWN` sentinels, absent
optionals are `None` or `()`, and list inputs are coerced
to tuples so the type invariant always holds. Mapping an
unknown *string* onto an enum is the mapper's job
(`infrastructure/db/mappers/job.py`), not the constructor's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from app.domain.common.ids import JobId
from app.domain.common.text_norm import Seniority
from app.domain.job.salary import SalaryInfo

# The arrangement vocabulary lives below both layers that use it - the
# posting field here and the candidate's accepted arrangements in
# `SearchPreferences` - so it is re-exported rather than owned. The import
# stays: everything in the tree imports `RemoteType` from here.
from app.domain.job.workplace import RemoteType


class EmploymentType(StrEnum):
    """The engagement cadence. `UNKNOWN` when the posting does not say."""

    FULL_TIME = "FULL_TIME"
    PART_TIME = "PART_TIME"
    CONTRACT = "CONTRACT"
    TEMPORARY = "TEMPORARY"
    INTERNSHIP = "INTERNSHIP"
    FREELANCE = "FREELANCE"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


def enum_or_unknown[E: StrEnum](enum_cls: type[E], value: object) -> E:
    """Map a raw value onto `enum_cls`, falling back to `UNKNOWN`.

    A posting that says something no vocabulary knows must
    surface as `UNKNOWN`, never as a crash (spec §12: the
    constructor is total). Every vocabulary here carries an
    `UNKNOWN` member, so the fallback is total too. This is
    the single conversion point for raw strings arriving
    from a source or a persistence layer.
    """
    if isinstance(value, str):
        try:
            return enum_cls(value)
        except ValueError:
            pass
    return enum_cls("UNKNOWN")


def _datetime_or_none(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


@dataclass(frozen=True, slots=True)
class Job:
    """A normalized job posting (spec §12)."""

    id: JobId
    source: str
    source_job_id: str
    title: str
    company: str
    company_normalized: str
    location: tuple[str, ...] = ()
    remote_type: RemoteType = RemoteType.UNKNOWN
    employment_type: EmploymentType = EmploymentType.UNKNOWN
    seniority: Seniority = Seniority.UNKNOWN
    description: str = ""
    requirements: tuple[str, ...] = ()
    preferred_requirements: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    salary: SalaryInfo | None = None
    posted_at: datetime | None = None
    deadline: datetime | None = None
    job_url: str = ""
    apply_url: str | None = None
    easy_apply: bool | None = None
    raw_source_data: dict[str, Any] = field(default_factory=dict)
    fingerprint: str = ""

    def __post_init__(self) -> None:
        # Accept any iterable from a normalizer and store the
        # declared tuple type, so the invariant holds even when
        # a caller hands us a list.
        object.__setattr__(self, "location", tuple(self.location))
        object.__setattr__(self, "requirements", tuple(self.requirements))
        object.__setattr__(self, "preferred_requirements", tuple(self.preferred_requirements))
        object.__setattr__(self, "skills", tuple(self.skills))

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe lossless serialization."""
        return {
            "id": self.id,
            "source": self.source,
            "source_job_id": self.source_job_id,
            "title": self.title,
            "company": self.company,
            "company_normalized": self.company_normalized,
            "location": list(self.location),
            "remote_type": self.remote_type.value,
            "employment_type": self.employment_type.value,
            "seniority": self.seniority.value,
            "description": self.description,
            "requirements": list(self.requirements),
            "preferred_requirements": list(self.preferred_requirements),
            "skills": list(self.skills),
            "salary": self.salary.to_dict() if self.salary is not None else None,
            "posted_at": self.posted_at.isoformat() if self.posted_at is not None else None,
            "deadline": self.deadline.isoformat() if self.deadline is not None else None,
            "job_url": self.job_url,
            "apply_url": self.apply_url,
            "easy_apply": self.easy_apply,
            "raw_source_data": dict(self.raw_source_data),
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Job:
        """Inverse of `to_dict`; unknown enum strings become `UNKNOWN`."""
        return cls(
            id=JobId(str(data["id"])),
            source=str(data["source"]),
            source_job_id=str(data["source_job_id"]),
            title=str(data["title"]),
            company=str(data["company"]),
            company_normalized=str(data["company_normalized"]),
            location=tuple(str(part) for part in data.get("location") or ()),
            remote_type=enum_or_unknown(RemoteType, data.get("remote_type")),
            employment_type=enum_or_unknown(EmploymentType, data.get("employment_type")),
            seniority=enum_or_unknown(Seniority, data.get("seniority")),
            description=str(data.get("description") or ""),
            requirements=tuple(str(part) for part in data.get("requirements") or ()),
            preferred_requirements=tuple(
                str(part) for part in data.get("preferred_requirements") or ()
            ),
            skills=tuple(str(part) for part in data.get("skills") or ()),
            salary=(
                SalaryInfo.from_dict(data["salary"]) if data.get("salary") is not None else None
            ),
            posted_at=_datetime_or_none(data.get("posted_at")),
            deadline=_datetime_or_none(data.get("deadline")),
            job_url=str(data.get("job_url") or ""),
            apply_url=data.get("apply_url"),
            easy_apply=data.get("easy_apply"),
            raw_source_data=dict(data.get("raw_source_data") or {}),
            fingerprint=str(data.get("fingerprint") or ""),
        )


__all__ = ["EmploymentType", "Job", "JobId", "RemoteType", "enum_or_unknown"]
