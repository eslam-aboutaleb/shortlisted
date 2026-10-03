"""Strict Pydantic schemas for profile extraction.

These are the typed contract the extraction agent's output
must satisfy. They mirror `prompts/extract_profile/schema.json`
exactly, with one addition that matters more than anything
else here: **`extra='forbid'` on every model**.

A model that invents a field is rejected at the boundary.
There is no `race`, `gender`, `age` or `religion` property
anywhere in this module, so a demographic claim cannot be
stored even by accident - the schema has nowhere to put one
(spec §20). The deterministic claim->evidence check in
`extract_profile.py` remains the authoritative gate; these
schemas are the shape gate in front of it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Strict(BaseModel):
    """Base model: no extra fields, ever."""

    model_config = ConfigDict(extra="forbid")


class EvidenceItem(_Strict):
    """One excerpt of source text backing a claim."""

    excerpt: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    section: str | None = None

    @field_validator("end")
    @classmethod
    def _end_after_start(cls, value: int, info: object) -> int:
        start = info.data.get("start", 0)  # type: ignore[attr-defined]
        if value < start:
            raise ValueError("end must be >= start")
        return value


class PersonalInfo(_Strict):
    """The candidate's identity. No demographic fields exist."""

    full_name: str = Field(min_length=1)
    email: str = Field(min_length=1)
    phone: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    headline: str | None = None
    summary: str | None = None
    links: list[str] = Field(default_factory=list)


class WorkExperience(_Strict):
    """One role. Dates are ISO strings; the agent validates them."""

    title: str = Field(min_length=1)
    organization: str | None = None
    description: str | None = None
    started_on: str | None = None
    ended_on: str | None = None
    is_current: bool = False
    months_duration: int | None = Field(default=None, ge=0, le=600)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(default_factory=list)


class Project(_Strict):
    name: str = Field(min_length=1)
    description: str | None = None
    started_on: str | None = None
    ended_on: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(default_factory=list)


class Education(_Strict):
    degree: str | None = None
    field_of_study: str | None = None
    institution: str | None = None
    started_on: str | None = None
    ended_on: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(default_factory=list, min_length=1)


class Certification(_Strict):
    name: str = Field(min_length=1)
    issuer: str | None = None
    issued_on: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(default_factory=list)


class LanguageSkill(_Strict):
    language: str = Field(min_length=1)
    proficiency: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(default_factory=list)


class Achievement(_Strict):
    description: str = Field(min_length=1)
    category: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(default_factory=list)


#: The categories a fact may carry. Mirrors the JSON schema enum.
FactCategory = Literal[
    "experience",
    "project",
    "skill",
    "education",
    "certification",
    "language",
    "achievement",
    "industry",
    "portfolio",
]


class Fact(_Strict):
    """One extracted career fact, with the evidence that backs it."""

    category: FactCategory
    title: str = Field(min_length=1)
    organization: str | None = None
    description: str | None = None
    started_on: str | None = None
    ended_on: str | None = None
    is_current: bool = False
    months_duration: int | None = Field(default=None, ge=0, le=600)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: list[EvidenceItem] = Field(min_length=1)


class ExtractionPayload(_Strict):
    """The whole extraction output, validated as one object."""

    candidate: PersonalInfo
    facts: list[Fact] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


__all__ = [
    "Achievement",
    "Certification",
    "Education",
    "EvidenceItem",
    "ExtractionPayload",
    "Fact",
    "FactCategory",
    "LanguageSkill",
    "PersonalInfo",
    "Project",
    "WorkExperience",
]
