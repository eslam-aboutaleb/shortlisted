"""Resume entity invariants (master plan §2.4.1).

The original upload is immutable forever; every other resume
is a one-level derivation of it. These tests pin the
invariants the selection screen depends on.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume.resume import Resume, ResumeKind

pytestmark = pytest.mark.unit

_CANDIDATE_ID = CandidateId("local-candidate")
_CREATED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _original(label: str = "Original CV") -> Resume:
    return Resume(
        id=ResumeId("resume-1"),
        candidate_id=_CANDIDATE_ID,
        label=label,
        kind=ResumeKind.ORIGINAL,
        file_ref="obj-1",
        content_hash="hash-1",
        created_at=_CREATED_AT,
    )


def _variant(parent: Resume, label: str = "Variant") -> Resume:
    return Resume(
        id=ResumeId("resume-2"),
        candidate_id=parent.candidate_id,
        label=label,
        kind=ResumeKind.VARIANT,
        file_ref="obj-2",
        content_hash="hash-2",
        parent_resume_id=parent.id,
    )


class TestOriginalImmutability:
    def test_update_on_original_raises(self) -> None:
        with pytest.raises(PermanentError):
            _original().update(label="Renamed")

    def test_update_on_original_is_a_permanent_error(self) -> None:
        with pytest.raises(PermanentError) as exc_info:
            _original().update(label="Renamed")
        assert exc_info.value.code == "permanent"

    def test_in_place_mutation_raises(self) -> None:
        resume = _original()
        with pytest.raises(FrozenInstanceError):
            resume.label = "Renamed"

    def test_derive_from_variant_raises(self) -> None:
        variant = _variant(_original())
        with pytest.raises(PermanentError):
            variant.derive(
                id=ResumeId("resume-3"),
                label="Grandchild",
                file_ref="obj-3",
                content_hash="hash-3",
            )

    def test_derive_from_tailored_raises(self) -> None:
        original = _original()
        tailored = original.derive(
            id=ResumeId("resume-3"),
            label="Tailored",
            kind=ResumeKind.TAILORED,
            file_ref="obj-3",
            content_hash="hash-3",
        )
        with pytest.raises(PermanentError):
            tailored.derive(
                id=ResumeId("resume-4"),
                label="Grandchild",
                file_ref="obj-4",
                content_hash="hash-4",
            )

    def test_derive_cannot_create_an_original(self) -> None:
        with pytest.raises(PermanentError):
            _original().derive(
                id=ResumeId("resume-3"),
                label="Another original",
                kind=ResumeKind.ORIGINAL,
                file_ref="obj-3",
                content_hash="hash-3",
            )


class TestDerive:
    def test_derive_returns_a_child_with_a_parent_link(self) -> None:
        original = _original()
        variant = original.derive(
            id=ResumeId("resume-2"),
            label="Backend-focused CV",
            file_ref="obj-2",
            content_hash="hash-2",
        )
        assert variant.kind is ResumeKind.VARIANT
        assert variant.parent_resume_id == original.id
        assert variant.candidate_id == original.candidate_id
        assert variant.label == "Backend-focused CV"

    def test_derive_can_create_a_tailored_resume(self) -> None:
        tailored = _original().derive(
            id=ResumeId("resume-3"),
            label="Tailored for AI backend",
            kind=ResumeKind.TAILORED,
            file_ref="obj-3",
            content_hash="hash-3",
        )
        assert tailored.kind is ResumeKind.TAILORED
        assert tailored.parent_resume_id == ResumeId("resume-1")

    def test_derive_does_not_mutate_the_original(self) -> None:
        original = _original()
        original.derive(
            id=ResumeId("resume-2"),
            label="Variant",
            file_ref="obj-2",
            content_hash="hash-2",
        )
        assert original.kind is ResumeKind.ORIGINAL
        assert original.parent_resume_id is None
        assert original.label == "Original CV"

    def test_derive_passes_created_at_through(self) -> None:
        derived = _original().derive(
            id=ResumeId("resume-2"),
            label="Variant",
            file_ref="obj-2",
            content_hash="hash-2",
            created_at=_CREATED_AT,
        )
        assert derived.created_at == _CREATED_AT


class TestValidation:
    def test_variant_without_parent_raises(self) -> None:
        with pytest.raises(PermanentError):
            Resume(
                id=ResumeId("resume-2"),
                candidate_id=_CANDIDATE_ID,
                label="Variant",
                kind=ResumeKind.VARIANT,
                file_ref="obj-2",
                content_hash="hash-2",
            )

    def test_tailored_without_parent_raises(self) -> None:
        with pytest.raises(PermanentError):
            Resume(
                id=ResumeId("resume-3"),
                candidate_id=_CANDIDATE_ID,
                label="Tailored",
                kind=ResumeKind.TAILORED,
                file_ref="obj-3",
                content_hash="hash-3",
            )

    def test_original_with_parent_raises(self) -> None:
        with pytest.raises(PermanentError):
            Resume(
                id=ResumeId("resume-1"),
                candidate_id=_CANDIDATE_ID,
                label="Original CV",
                kind=ResumeKind.ORIGINAL,
                file_ref="obj-1",
                content_hash="hash-1",
                parent_resume_id=ResumeId("resume-0"),
            )

    def test_empty_label_raises(self) -> None:
        with pytest.raises(PermanentError):
            _original(label="   ")

    def test_empty_content_hash_raises(self) -> None:
        with pytest.raises(PermanentError):
            Resume(
                id=ResumeId("resume-1"),
                candidate_id=_CANDIDATE_ID,
                label="Original CV",
                kind=ResumeKind.ORIGINAL,
                file_ref="obj-1",
                content_hash="",
            )

    def test_empty_file_ref_raises(self) -> None:
        with pytest.raises(PermanentError):
            Resume(
                id=ResumeId("resume-1"),
                candidate_id=_CANDIDATE_ID,
                label="Original CV",
                kind=ResumeKind.ORIGINAL,
                file_ref="",
                content_hash="hash-1",
            )


class TestUpdate:
    def test_update_on_a_variant_returns_a_copy(self) -> None:
        variant = _variant(_original())
        updated = variant.update(label="Renamed variant")
        assert updated.label == "Renamed variant"
        assert updated.id == variant.id
        assert updated.parent_resume_id == variant.parent_resume_id
        assert updated.kind is ResumeKind.VARIANT

    def test_update_leaves_the_source_untouched(self) -> None:
        variant = _variant(_original())
        variant.update(label="Renamed variant")
        assert variant.label == "Variant"

    def test_update_keeps_omitted_fields(self) -> None:
        variant = _variant(_original())
        updated = variant.update(file_ref="obj-new")
        assert updated.label == variant.label
        assert updated.content_hash == variant.content_hash
        assert updated.file_ref == "obj-new"

    def test_update_revalidates_the_result(self) -> None:
        variant = _variant(_original())
        with pytest.raises(PermanentError):
            variant.update(label="   ")


class TestProperties:
    def test_is_original(self) -> None:
        assert _original().is_original is True
        assert _variant(_original()).is_original is False

    def test_kind_round_trips_through_the_enum(self) -> None:
        assert ResumeKind("variant") is ResumeKind.VARIANT
        assert ResumeKind.TAILORED.value == "tailored"
