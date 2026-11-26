"""Render use case: tailored version -> PDF artifact (§2.4.5, §2.4.6).

The use case loads the resume and its latest
tailored version, renders the version's blocks,
validates the artifact against the ATS format
rules, stores it encrypted, and records the
stored object on the version row. A version that
does not exist yet - or an artifact an ATS
cannot read - is refused before anything is
stored.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from app.application.resume.render import (
    RenderResult,
    render_resume_pdf,
)
from app.application.resume.tailoring import tailor_resume
from app.domain.candidate.career import ResumeDocument
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.ports import StoredObject
from app.domain.resume import (
    EmphasizeProject,
    ReorderBullets,
    TailoringRequest,
    bullet_ids,
    extract_blocks,
)
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

_CANDIDATE_ID = CandidateId("local-candidate")

_CV_TEXT = """\
Jane Candidate
Senior Backend Engineer

SUMMARY
-------
Backend engineer with 8 years of experience building distributed systems.

EXPERIENCE
----------
Senior Backend Engineer, Acme Systems (2021 - present)
- Designed the job-matching service that serves 2M requests a day
- Cut p99 latency from 900ms to 120ms by moving hot paths to Go
- Mentored three engineers to promotion

SKILLS
------
- Python
- Go
"""


class _FakeStorage:
    """An in-memory `Storage`, so the test stays I/O-free.

    Ownership is enforced like the real encrypted
    storage: a read for another candidate fails.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.owners: dict[str, CandidateId] = {}

    async def put(
        self,
        data: bytes,
        *,
        content_type: str,
        owner: CandidateId,
        prefix: str,
    ) -> StoredObject:
        content_hash = hashlib.sha256(data).hexdigest()
        object_id = f"{prefix}-{content_hash[:32]}"
        self.objects[object_id] = data
        self.owners[object_id] = owner
        return StoredObject(
            object_id=object_id,
            size_bytes=len(data),
            content_type=content_type,
            content_hash=content_hash,
            created_at=datetime.now(UTC),
        )

    async def get(self, object_id: str, *, owner: CandidateId) -> bytes:
        if self.owners.get(object_id) != owner:
            raise PermanentError("blocked: owner mismatch")
        return self.objects[object_id]

    async def delete(self, object_id: str, *, owner: CandidateId) -> None:
        if self.owners.get(object_id) == owner:
            self.objects.pop(object_id, None)
            self.owners.pop(object_id, None)

    async def exists(self, object_id: str, *, owner: CandidateId) -> bool:
        return self.owners.get(object_id) == owner


class _FakeRenderer:
    """A renderer that records what it was asked to render."""

    def __init__(self, pdf_bytes: bytes = b"%PDF-1.4 rendered") -> None:
        self.pdf_bytes = pdf_bytes
        self.calls: list[tuple[str, list[str]]] = []
        self.docx_calls: list[tuple[str, list[str]]] = []

    async def render_pdf(
        self, blocks: tuple[Any, ...], *, title: str = "Resume"
    ) -> bytes:
        self.calls.append((title, [block.text for block in blocks]))
        return self.pdf_bytes

    async def render_docx(
        self, blocks: tuple[Any, ...], *, title: str = "Resume"
    ) -> bytes:
        self.docx_calls.append((title, [block.text for block in blocks]))
        return b"PK\x03\x04 rendered"


class _FakeValidator:
    """An ATS validator with a scripted verdict."""

    def __init__(self, valid: bool = True) -> None:
        self.valid = valid
        self.calls: list[tuple[bytes, str]] = []

    async def validate(self, pdf_bytes: bytes, *, filename: str) -> dict[str, Any]:
        self.calls.append((pdf_bytes, filename))
        return {
            "valid": self.valid,
            "violations": [] if self.valid else ["the artifact has 3 pages"],
            "filename": filename,
        }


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


def _tailoring_request(document: ResumeDocument) -> TailoringRequest:
    return TailoringRequest(
        candidate_id=_CANDIDATE_ID,
        resume_id=document.id,
        job_description="Senior AI backend engineer",
        instructions="emphasise the experience block",
    )


async def _seed_tailored_version(
    uow: InMemoryUnitOfWork, document: ResumeDocument
) -> None:
    """Tailor the document once, so a version exists to render."""
    blocks = extract_blocks(_CV_TEXT)
    experience = next(block for block in blocks if block.heading == "EXPERIENCE")
    await tailor_resume(
        uow=uow,
        request=_tailoring_request(document),
        operations=(
            EmphasizeProject(block_id=experience.id),
            ReorderBullets(
                block_id=experience.id,
                bullet_ids=tuple(reversed(bullet_ids(experience))),
            ),
        ),
        prompt_version="tailoring-v1",
    )


class TestRenderResumePdf:
    async def test_renders_the_latest_version_and_records_the_object(
        self,
    ) -> None:
        document = _document()
        storage = _FakeStorage()
        renderer = _FakeRenderer()
        validator = _FakeValidator()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            await _seed_tailored_version(uow, document)

            result = await render_resume_pdf(
                uow=uow,
                storage=storage,
                renderer=renderer,
                ats_validator=validator,
                candidate_id=_CANDIDATE_ID,
                resume_id=document.id,
            )

            assert isinstance(result, RenderResult)
            assert result.pdf_bytes == b"%PDF-1.4 rendered"
            # The artifact is stored under the resume-pdf prefix.
            assert result.stored_object.object_id.startswith("resume-pdf-")
            assert (
                await storage.get(result.stored_object.object_id, owner=_CANDIDATE_ID)
                == b"%PDF-1.4 rendered"
            )
            # The version row records the object and the ATS verdict.
            assert result.version.pdf_object_id == result.stored_object.object_id
            assert result.version.is_ats_safe is True
            assert result.version.validation_report["ats"]["valid"] is True
            # The claim report from tailoring is still there.
            assert result.version.validation_report["valid"] is True
            rows = uow.session.committed_rows("resume_versions")
            assert rows[0]["pdf_object_id"] == result.stored_object.object_id
            assert rows[0]["is_ats_safe"] is True

    async def test_the_rendered_blocks_come_from_the_tailored_text(
        self,
    ) -> None:
        document = _document()
        renderer = _FakeRenderer()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            await _seed_tailored_version(uow, document)

            await render_resume_pdf(
                uow=uow,
                storage=_FakeStorage(),
                renderer=renderer,
                ats_validator=_FakeValidator(),
                candidate_id=_CANDIDATE_ID,
                resume_id=document.id,
            )

            # The bullets were reordered by the tailoring, so the
            # rendered experience block leads with the last bullet.
            title, rendered = renderer.calls[0]
            assert title == "cv.pdf"
            experience = next(
                text for text in rendered if "Mentored three engineers" in text
            )
            assert experience.index("Mentored three engineers") < experience.index(
                "Designed the job-matching"
            )

    async def test_a_resume_without_a_tailored_version_is_refused(
        self,
    ) -> None:
        document = _document()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            with pytest.raises(PermanentError) as exc_info:
                await render_resume_pdf(
                    uow=uow,
                    storage=_FakeStorage(),
                    renderer=_FakeRenderer(),
                    ats_validator=_FakeValidator(),
                    candidate_id=_CANDIDATE_ID,
                    resume_id=document.id,
                )
            assert "tailoring" in exc_info.value.message

    async def test_a_missing_resume_is_refused(self) -> None:
        async with InMemoryUnitOfWork() as uow:
            with pytest.raises(PermanentError):
                await render_resume_pdf(
                    uow=uow,
                    storage=_FakeStorage(),
                    renderer=_FakeRenderer(),
                    ats_validator=_FakeValidator(),
                    candidate_id=_CANDIDATE_ID,
                    resume_id=ResumeId("resume-missing"),
                )

    async def test_an_ats_unsafe_artifact_is_refused_and_stored_nowhere(
        self,
    ) -> None:
        document = _document()
        storage = _FakeStorage()
        validator = _FakeValidator(valid=False)
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            await _seed_tailored_version(uow, document)

            with pytest.raises(PermanentError) as exc_info:
                await render_resume_pdf(
                    uow=uow,
                    storage=storage,
                    renderer=_FakeRenderer(),
                    ats_validator=validator,
                    candidate_id=_CANDIDATE_ID,
                    resume_id=document.id,
                )
            assert "ATS" in exc_info.value.message
            assert exc_info.value.details["violations"] == ["the artifact has 3 pages"]
            # Nothing was stored and the version was left untouched.
            assert storage.objects == {}
            rows = uow.session.committed_rows("resume_versions")
            assert rows[0]["pdf_object_id"] is None
            assert rows[0]["is_ats_safe"] is True

    async def test_the_validator_sees_a_sanitized_filename(self) -> None:
        document = _document()
        validator = _FakeValidator()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            await _seed_tailored_version(uow, document)
            await render_resume_pdf(
                uow=uow,
                storage=_FakeStorage(),
                renderer=_FakeRenderer(),
                ats_validator=validator,
                candidate_id=_CANDIDATE_ID,
                resume_id=document.id,
            )
            _pdf_bytes, filename = validator.calls[0]
            assert filename == "cv.pdf"

    async def test_the_latest_of_several_versions_is_rendered(
        self,
    ) -> None:
        document = _document()
        renderer = _FakeRenderer()
        async with InMemoryUnitOfWork() as uow:
            await uow.repositories.resumes.add(document)
            await uow.commit()
            await _seed_tailored_version(uow, document)
            # A second tailoring chains onto the first.
            blocks = extract_blocks(_CV_TEXT)
            skills = next(block for block in blocks if block.heading == "SKILLS")
            from app.application.resume.tailoring import tailor_resume as tailor

            second = await tailor(
                uow=uow,
                request=_tailoring_request(document),
                operations=(EmphasizeProject(block_id=skills.id),),
                prompt_version="tailoring-v2",
            )

            result = await render_resume_pdf(
                uow=uow,
                storage=_FakeStorage(),
                renderer=renderer,
                ats_validator=_FakeValidator(),
                candidate_id=_CANDIDATE_ID,
                resume_id=document.id,
            )
            assert result.version.id == second.version.id
            assert result.version.version_number == 2
