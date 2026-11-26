"""Resume tailoring use case: operations are validated, not trusted.

The model returns an operation list over the resume's own
blocks. The use case validates that list against the real
blocks and the resume's own numeric claims, records the
attempt, and commits only when validation passed: a
tailoring that changed a number is blocked and nothing is
written.
"""

from __future__ import annotations

import pytest

from app.application.resume import create_resume_variant, tailor_resume
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.resume import (
    EmphasizeProject,
    ReorderBullets,
    ResumeKind,
    Reword,
    TailoringRequest,
    bullet_ids,
    extract_blocks,
)
from app.domain.resume.tailoring import operation_to_dict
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

PROJECTS
- RAG chatbot with 2000 documents

SKILLS
- Python
- FastAPI
"""


def _document(text: str = _CV_TEXT, *, is_scanned: bool = False) -> ResumeDocument:
    return ResumeDocument(
        id=ResumeId("resume-original"),
        candidate_id=_CANDIDATE_ID,
        filename="cv.pdf",
        content_type="application/pdf",
        content_hash="hash-original",
        storage_object_id="obj-original",
        size_bytes=1024,
        text=text,
        is_scanned=is_scanned,
    )


def _request(document: ResumeDocument) -> TailoringRequest:
    return TailoringRequest(
        candidate_id=_CANDIDATE_ID,
        resume_id=document.id,
        job_description="Senior AI backend engineer",
        instructions="emphasise the project and lead with the team work",
    )


class TestTailorResume:
    async def test_records_operations_prompt_version_and_validation(self) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            blocks = extract_blocks(_CV_TEXT)
            experience = next(b for b in blocks if b.heading == "EXPERIENCE")
            projects = next(b for b in blocks if b.heading == "PROJECTS")
            operations = (
                EmphasizeProject(block_id=projects.id),
                ReorderBullets(
                    block_id=experience.id,
                    bullet_ids=tuple(reversed(bullet_ids(experience))),
                ),
            )
            result = await tailor_resume(
                uow=uow,
                request=_request(document),
                operations=operations,
                prompt_version="tailoring-v1",
            )
            assert result.report.valid
            assert result.version.version_number == 1
            assert result.version.operations == operations
            assert result.version.prompt_version == "tailoring-v1"
            assert result.version.validation_report["valid"] is True
            # The bullets really were reordered.
            assert result.tailored_text.index(
                "Led a team"
            ) < result.tailored_text.index("Built APIs")
            rows = uow.session.committed_rows("resume_versions")
            assert len(rows) == 1
            assert rows[0]["resume_id"] == str(document.id)
            assert rows[0]["operations"] == [
                operation_to_dict(operation) for operation in operations
            ]
            assert rows[0]["prompt_version"] == "tailoring-v1"
            assert rows[0]["validation_report"]["valid"] is True

    async def test_a_second_tailoring_chains_the_version(self) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            blocks = extract_blocks(_CV_TEXT)
            projects = next(b for b in blocks if b.heading == "PROJECTS")
            first = await tailor_resume(
                uow=uow,
                request=_request(document),
                operations=(EmphasizeProject(block_id=projects.id),),
                prompt_version="tailoring-v1",
            )
            second = await tailor_resume(
                uow=uow,
                request=_request(document),
                operations=(EmphasizeProject(block_id=projects.id),),
                prompt_version="tailoring-v2",
            )
            assert second.version.version_number == 2
            assert second.version.parent_version_id == first.version.id

    async def test_a_tailoring_that_changes_numbers_is_blocked_and_commits_nothing(
        self,
    ) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            blocks = extract_blocks(_CV_TEXT)
            summary = next(b for b in blocks if b.heading == "SUMMARY")
            session = uow.session
            with pytest.raises(PermanentError) as exc_info:
                await tailor_resume(
                    uow=uow,
                    request=_request(document),
                    operations=(
                        Reword(
                            block_id=summary.id,
                            replacement_text=(
                                "Engineer with 10 years of Python experience building APIs."
                            ),
                        ),
                    ),
                    prompt_version="tailoring-v1",
                )
            assert exc_info.value.details["violations"] == ["10"]
            assert session.committed_rows("resume_versions") == []

    async def test_an_unknown_block_id_is_rejected_and_commits_nothing(self) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            session = uow.session
            with pytest.raises(PermanentError) as exc_info:
                await tailor_resume(
                    uow=uow,
                    request=_request(document),
                    operations=(EmphasizeProject(block_id="block-99"),),
                    prompt_version="tailoring-v1",
                )
            assert exc_info.value.details["block_id"] == "block-99"
            assert session.committed_rows("resume_versions") == []

    async def test_a_missing_resume_raises(self) -> None:
        async with InMemoryUnitOfWork() as uow:
            with pytest.raises(PermanentError):
                await tailor_resume(
                    uow=uow,
                    request=TailoringRequest(
                        candidate_id=_CANDIDATE_ID,
                        resume_id=ResumeId("resume-missing"),
                        job_description="AI backend engineer",
                        instructions="tailor it",
                    ),
                    operations=(),
                    prompt_version="tailoring-v1",
                )

    async def test_a_scanned_resume_cannot_be_tailored(self) -> None:
        document = _document(is_scanned=True)
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            with pytest.raises(PermanentError) as exc_info:
                await tailor_resume(
                    uow=uow,
                    request=_request(document),
                    operations=(),
                    prompt_version="tailoring-v1",
                )
            assert "scanned" in exc_info.value.message

    async def test_list_for_candidate_round_trips_the_new_fields(self) -> None:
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
            listed = await uow.repositories.resumes.list_for_candidate(
                candidate_id=_CANDIDATE_ID
            )
            assert [resume.id for resume in listed] == [
                document.id,
                result.resume.id,
            ]
            assert listed[0].kind is ResumeKind.ORIGINAL
            assert listed[1].kind is ResumeKind.VARIANT
            assert listed[1].parent_resume_id == document.id
