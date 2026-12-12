"""Explicit domain <-> ORM mappers for the candidate aggregate.

Domain value objects are deliberately *not* mapped automatically
(`models.py` docstring): a domain change must not silently alter a
column. These functions are the only place a domain entity becomes a
row and back, so a schema drift shows up here as a type error rather
than as a silent data loss.

Identifier conversion: domain ids are opaque `str` NewTypes (they
arrive from several generators), while the database keys are UUIDs.
The mappers are the boundary that converts between the two.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
    ResumeDocument,
)
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.domain.resume.resume import ResumeKind
from app.domain.resume.tailoring import (
    ResumeVersionRecord,
    operation_from_dict,
    operation_to_dict,
)
from app.infrastructure.db.models import (
    CandidateProfile as CandidateProfileModel,
)
from app.infrastructure.db.models import CareerFact as CareerFactModel
from app.infrastructure.db.models import Resume as ResumeModel
from app.infrastructure.db.models import ResumeVersion as ResumeVersionModel


def profile_to_model(profile: CandidateProfile) -> CandidateProfileModel:
    """A domain profile as a row. `id`/`created_at` are server-generated."""
    return CandidateProfileModel(
        candidate_id=str(profile.candidate_id),
        full_name=profile.full_name,
        email=profile.email,
        phone=profile.phone,
        location_city=profile.location_city,
        location_country=profile.location_country,
        headline=profile.headline,
        summary=profile.summary,
        links=list(profile.links) if profile.links else None,
        original_resume_id=_to_uuid(profile.original_resume_id),
        source_content_hash=profile.source_content_hash,
    )


def profile_to_domain(row: CandidateProfileModel) -> CandidateProfile:
    return CandidateProfile(
        candidate_id=CandidateId(row.candidate_id),
        full_name=row.full_name,
        email=row.email,
        phone=row.phone,
        location_city=row.location_city,
        location_country=row.location_country,
        headline=row.headline,
        summary=row.summary,
        links=tuple(row.links or ()),
        original_resume_id=_from_uuid(row.original_resume_id),
        extracted_at=cast(datetime | None, row.created_at),
        source_content_hash=row.source_content_hash,
    )


def resume_to_model(document: ResumeDocument) -> ResumeModel:
    return ResumeModel(
        id=uuid.UUID(str(document.id)),
        candidate_id=str(document.candidate_id),
        filename=document.filename,
        content_type=document.content_type,
        content_hash=document.content_hash,
        storage_object_id=document.storage_object_id,
        size_bytes=document.size_bytes,
        text_extracted=document.text,
        label=document.label,
        kind=document.kind.name,
        parent_resume_id=_to_uuid(document.parent_resume_id),
        # Derived from `kind`, never written independently.
        is_original=document.is_original,
        is_scanned=document.is_scanned,
        page_count=document.page_count,
        extraction_error=document.extraction_error,
        extraction_failed_at=document.extraction_failed_at,
    )


def resume_to_domain(row: ResumeModel) -> ResumeDocument:
    return ResumeDocument(
        id=ResumeId(str(row.id)),
        candidate_id=CandidateId(row.candidate_id),
        filename=row.filename,
        content_type=row.content_type,
        content_hash=row.content_hash,
        storage_object_id=row.storage_object_id,
        size_bytes=row.size_bytes,
        text=row.text_extracted or "",
        label=row.label or "",
        kind=ResumeKind[row.kind] if row.kind else ResumeKind.ORIGINAL,
        parent_resume_id=_from_uuid(row.parent_resume_id),
        is_scanned=row.is_scanned,
        page_count=row.page_count,
        uploaded_at=cast("datetime | None", row.created_at),
        extraction_error=row.extraction_error,
        extraction_failed_at=row.extraction_failed_at,
    )


def resume_version_to_model(version: ResumeVersionRecord) -> ResumeVersionModel:
    """A recorded tailoring version as a row (§2.4.8)."""
    return ResumeVersionModel(
        id=uuid.UUID(str(version.id)),
        candidate_id=str(version.candidate_id),
        resume_id=uuid.UUID(str(version.resume_id)),
        parent_version_id=_to_uuid(version.parent_version_id),
        version_number=version.version_number,
        tailored_text=version.tailored_text,
        operations=[operation_to_dict(operation) for operation in version.operations] or None,
        tailoring_rationale=version.tailoring_rationale,
        pdf_object_id=version.pdf_object_id,
        prompt_version=version.prompt_version,
        is_ats_safe=version.is_ats_safe,
        validation_report=version.validation_report or None,
    )


def resume_version_to_domain(row: ResumeVersionModel) -> ResumeVersionRecord:
    return ResumeVersionRecord(
        id=str(row.id),
        candidate_id=CandidateId(row.candidate_id),
        resume_id=ResumeId(str(row.resume_id)),
        parent_version_id=None if row.parent_version_id is None else str(row.parent_version_id),
        version_number=row.version_number,
        tailored_text=row.tailored_text,
        operations=tuple(operation_from_dict(operation) for operation in row.operations or ()),
        prompt_version=row.prompt_version or "",
        validation_report=dict(row.validation_report or {}),
        tailoring_rationale=row.tailoring_rationale,
        is_ats_safe=row.is_ats_safe,
        pdf_object_id=row.pdf_object_id,
        created_at=cast("datetime | None", row.created_at),
    )


def fact_to_model(fact: CareerFact) -> CareerFactModel:
    return CareerFactModel(
        id=uuid.UUID(str(fact.id)),
        candidate_id=str(fact.candidate_id),
        # The resume a fact was extracted from is not a domain field; it
        # is the source of the fact's first CV-text evidence span.
        resume_id=_resume_id_from_evidence(fact.evidence),
        category=fact.category.value,
        title=fact.title,
        organization=fact.organization,
        started_on=fact.started_on,
        ended_on=fact.ended_on,
        is_current=fact.is_current,
        months_duration=fact.months_duration,
        description=fact.description,
        origin=fact.origin.value,
        confidence=fact.confidence,
        allowed_for_application=fact.allowed_for_application,
        evidence=[_span_to_dict(span) for span in fact.evidence] or None,
    )


def fact_to_domain(row: CareerFactModel) -> CareerFact:
    return CareerFact(
        id=FactId(str(row.id)),
        candidate_id=CandidateId(row.candidate_id),
        category=FactCategory(row.category),
        title=row.title,
        organization=row.organization,
        description=row.description,
        started_on=row.started_on,
        ended_on=row.ended_on,
        months_duration=row.months_duration,
        origin=FactOrigin(row.origin),
        confidence=row.confidence,
        is_current=row.is_current,
        allowed_for_application=row.allowed_for_application,
        evidence=tuple(_span_from_dict(span) for span in row.evidence or ()),
    )


# -- helpers ---------------------------------------------------------------


def _to_uuid(value: str | None) -> uuid.UUID | None:
    return None if value is None else uuid.UUID(str(value))


def _from_uuid(value: uuid.UUID | None) -> ResumeId | None:
    return None if value is None else ResumeId(str(value))


def _resume_id_from_evidence(
    evidence: tuple[EvidenceSpan, ...],
) -> uuid.UUID | None:
    """The resume a CV-derived fact came from, from its first CV span."""
    for span in evidence:
        if span.source_kind is EvidenceKind.CV_TEXT:
            try:
                return uuid.UUID(span.source_id)
            except ValueError:
                return None
    return None


def _span_to_dict(span: EvidenceSpan) -> dict[str, Any]:
    return {
        "source_id": span.source_id,
        "source_kind": span.source_kind.value,
        "start": span.start,
        "end": span.end,
        "excerpt": span.excerpt,
        "section": span.section,
    }


def _span_from_dict(data: dict[str, Any]) -> EvidenceSpan:
    return EvidenceSpan(
        source_id=str(data["source_id"]),
        source_kind=EvidenceKind(str(data["source_kind"])),
        start=int(data["start"]),
        end=int(data["end"]),
        excerpt=str(data["excerpt"]),
        section=None if data.get("section") is None else str(data["section"]),
    )


__all__ = [
    "fact_to_domain",
    "fact_to_model",
    "profile_to_domain",
    "profile_to_model",
    "resume_to_domain",
    "resume_to_model",
    "resume_version_to_domain",
    "resume_version_to_model",
]
