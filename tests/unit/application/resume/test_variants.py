"""Resume variant creation.

A variant is a labelled, one-level derivation of the
original upload. The original itself never changes: it is
the immutable root of the chain, and deriving from
anything but an original is refused.
"""

from __future__ import annotations

import pytest

from app.application.resume import create_resume_variant
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume import ResumeKind, to_selection_resume
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

_CANDIDATE_ID = CandidateId("local-candidate")

_CV_TEXT = """\
SUMMARY
Engineer with 5 years of Python experience building APIs.

EXPERIENCE
Senior Engineer at Acme, where I built the billing platform.
- Built APIs for 1000 users
- Led a team of 5 engineers
"""


def _document(text: str = _CV_TEXT) -> ResumeDocument:
    return ResumeDocument(
        id=ResumeId("resume-original"),
        candidate_id=_CANDIDATE_ID,
        filename="cv.pdf",
        content_type="application/pdf",
        content_hash="hash-original",
        storage_object_id="obj-original",
        size_bytes=1024,
        text=text,
    )


def _variant_document(original: ResumeDocument) -> ResumeDocument:
    return ResumeDocument(
        id=ResumeId("resume-variant"),
        candidate_id=_CANDIDATE_ID,
        filename=original.filename,
        content_type=original.content_type,
        content_hash="hash-variant",
        storage_object_id=original.storage_object_id,
        size_bytes=original.size_bytes,
        text=original.text,
        label="Backend-focused CV",
        kind=ResumeKind.VARIANT,
        parent_resume_id=original.id,
    )


class TestCreateResumeVariant:
    async def test_variant_creation_sets_parent_and_kind(self) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            result = await create_resume_variant(
                uow=uow,
                candidate_id=_CANDIDATE_ID,
                original_resume_id=document.id,
                label="Backend-focused CV",
            )
            assert result.resume.kind is ResumeKind.VARIANT
            assert result.resume.parent_resume_id == document.id
            assert result.resume.candidate_id == _CANDIDATE_ID
            stored = await uow.repositories.resumes.get(
                result.resume.id, candidate_id=_CANDIDATE_ID
            )
            assert stored is not None
            assert stored.kind is ResumeKind.VARIANT
            assert stored.parent_resume_id == document.id
            assert stored.label == "Backend-focused CV"

    async def test_deriving_from_a_variant_does_not_chain(self) -> None:
        """The chain is exactly one level: a variant cannot be derived from."""
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            result = await create_resume_variant(
                uow=uow,
                candidate_id=_CANDIDATE_ID,
                original_resume_id=document.id,
                label="Backend-focused CV",
            )
            with pytest.raises(PermanentError):
                result.resume.derive(
                    id=ResumeId("resume-grandchild"),
                    label="Grandchild",
                    file_ref="obj-grandchild",
                    content_hash="hash-grandchild",
                )

    async def test_deriving_from_a_non_original_raises(self) -> None:
        original = _document()
        variant = _variant_document(original)
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(original)
            await uow.repositories.resumes.add(variant)
            await uow.commit()
            with pytest.raises(PermanentError) as exc_info:
                await create_resume_variant(
                    uow=uow,
                    candidate_id=_CANDIDATE_ID,
                    original_resume_id=variant.id,
                    label="Should not work",
                )
            assert exc_info.value.details["kind"] == "variant"

    async def test_the_original_is_unchanged_by_variant_creation(self) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            await create_resume_variant(
                uow=uow,
                candidate_id=_CANDIDATE_ID,
                original_resume_id=document.id,
                label="Backend-focused CV",
            )
            stored = await uow.repositories.resumes.get(
                document.id, candidate_id=_CANDIDATE_ID
            )
            assert stored is not None
            assert stored.kind is ResumeKind.ORIGINAL
            assert stored.parent_resume_id is None
            assert stored.label == ""
            with pytest.raises(PermanentError):
                to_selection_resume(stored).update(label="Renamed")

    async def test_a_missing_original_raises(self) -> None:
        async with InMemoryUnitOfWork() as uow:
            with pytest.raises(PermanentError):
                await create_resume_variant(
                    uow=uow,
                    candidate_id=_CANDIDATE_ID,
                    original_resume_id=ResumeId("resume-missing"),
                    label="No source",
                )

    async def test_an_empty_label_raises(self) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            with pytest.raises(PermanentError):
                await create_resume_variant(
                    uow=uow,
                    candidate_id=_CANDIDATE_ID,
                    original_resume_id=document.id,
                    label="   ",
                )


class TestToSelectionResume:
    def test_a_stored_document_maps_onto_the_selection_resume(self) -> None:
        document = _document()
        resume = to_selection_resume(document)
        assert resume.id == document.id
        assert resume.candidate_id == document.candidate_id
        assert resume.kind is ResumeKind.ORIGINAL
        assert resume.file_ref == document.storage_object_id
        assert resume.content_hash == document.content_hash
        # An unnamed original is labelled by its file.
        assert resume.label == document.filename
        assert resume.parent_resume_id is None

    def test_a_named_derivation_keeps_its_label_and_parent(self) -> None:
        resume = to_selection_resume(_variant_document(_document()))
        assert resume.label == "Backend-focused CV"
        assert resume.parent_resume_id == ResumeId("resume-original")
        assert resume.kind is ResumeKind.VARIANT
