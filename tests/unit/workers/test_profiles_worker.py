"""Unit tests: the profile worker's extraction record on the resume.

The extraction runs outside the upload request, and the wizard polls
for the profile it produces. A failed run that left no trace would
read exactly like a run still in progress until the poll's timeout
gave up, so the worker writes the failure onto the resume row before
the exception propagates, and a successful run clears what a previous
failure wrote. These tests pin both directions against the real use
case with in-memory stores, plus the bookkeeping rule that a record
which cannot be written never replaces the original failure.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import TracebackType
from typing import Self

import pytest

from app.domain.candidate.career import ResumeDocument
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, ResumeId
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.workers.profiles import ProfileDeps, ProfileRequest, execute

pytestmark = pytest.mark.unit

CV_TEXT = """\
Jane Candidate
Senior Backend Engineer

EXPERIENCE
Senior Backend Engineer, Acme Systems (2021 - present)
- Designed the job-matching service that serves 2M requests a day
"""

#: The scripted extraction, grounded in one verbatim CV line so the
#: extraction validator accepts it.
EXTRACTION_PAYLOAD = {
    "candidate": {
        "full_name": "Jane Candidate",
        "email": "jane@example.com",
        "headline": "Senior Backend Engineer",
    },
    "facts": [
        {
            "title": "Designed the job-matching service",
            "category": "project",
            "organization": "Acme Systems",
            "evidence": [
                {
                    "excerpt": "Designed the job-matching service that serves 2M requests a day",
                    "start": 0,
                    "end": 60,
                    "section": "EXPERIENCE",
                }
            ],
        }
    ],
    "education": [],
}

RESUME_ID = ResumeId("11111111-1111-1111-1111-111111111111")


class _SharedUnitOfWork(InMemoryUnitOfWork):
    """An in-memory UoW seeded from one shared session per test.

    The worker opens its own units of work - one for the use case, one
    for the failure record - so the test's seed and read-back must
    share the same store to observe either.
    """

    def __init__(self, shared: MemorySession) -> None:
        super().__init__()
        self._shared_session = shared

    async def __aenter__(self) -> Self:
        result = await super().__aenter__()
        session = self.session
        for table, rows in self._shared_session.committed.items():
            session.committed.setdefault(table, []).extend(rows)
        return result

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        session = self._session
        await super().__aexit__(exc_type, exc, tb)
        if session is not None:
            self._shared_session.committed = {
                table: list(rows) for table, rows in session.committed.items()
            }


def _seed_resume(session: MemorySession) -> None:
    session.committed.setdefault("resumes", []).append(
        {
            "id": str(RESUME_ID),
            "candidate_id": str(DEFAULT_CANDIDATE_ID),
            "filename": "cv.txt",
            "content_type": "text/plain",
            "content_hash": "a" * 64,
            "storage_object_id": "object-1",
            "size_bytes": len(CV_TEXT),
            "text": CV_TEXT,
            "label": "",
            "kind": "ORIGINAL",
            "parent_resume_id": None,
            "is_original": True,
            "is_scanned": False,
            "page_count": None,
            "extraction_error": None,
            "extraction_failed_at": None,
        }
    )


def _deps(session: MemorySession, llm: FakeLLMProvider) -> ProfileDeps:
    return ProfileDeps(
        uow_factory=lambda: _SharedUnitOfWork(session),
        llm_factory=lambda: llm,
        embeddings_factory=None,
        ids=None,
    )


def _request() -> ProfileRequest:
    return ProfileRequest(candidate_id=DEFAULT_CANDIDATE_ID, resume_id=RESUME_ID)


async def _read_resume(session: MemorySession) -> ResumeDocument:
    async with _SharedUnitOfWork(session) as uow:
        document = await uow.repositories.resumes.get(
            RESUME_ID, candidate_id=DEFAULT_CANDIDATE_ID
        )
    assert document is not None
    return document


async def test_a_failed_extraction_is_recorded_on_the_resume_and_propagates() -> None:
    session = MemorySession()
    _seed_resume(session)
    llm = FakeLLMProvider()
    llm.when(purpose="extraction").raises(RuntimeError("provider timed out"))

    with pytest.raises(RuntimeError, match="provider timed out"):
        await execute(_request(), _deps(session, llm))

    resume = await _read_resume(session)
    assert resume.extraction_error == "provider timed out"
    assert resume.extraction_failed_at is not None


async def test_a_successful_extraction_clears_the_recorded_failure() -> None:
    session = MemorySession()
    _seed_resume(session)
    async with _SharedUnitOfWork(session) as uow:
        await uow.repositories.resumes.record_extraction_error(
            RESUME_ID,
            candidate_id=DEFAULT_CANDIDATE_ID,
            error="provider timed out",
            failed_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
        )
        await uow.commit()

    llm = FakeLLMProvider()
    llm.when(purpose="extraction").returns(EXTRACTION_PAYLOAD)
    result = await execute(_request(), _deps(session, llm))

    assert result["facts"] == 1
    resume = await _read_resume(session)
    assert resume.extraction_error is None
    assert resume.extraction_failed_at is None


class _FailingRecordRepo:
    """A resumes repo whose failure record itself fails."""

    def __init__(self, inner: object) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)

    async def record_extraction_error(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database is gone")


class _BrokenRecordUnitOfWork(_SharedUnitOfWork):
    """The record write's unit of work, with a broken resumes repo."""

    async def __aenter__(self) -> Self:
        result = await super().__aenter__()
        self.repositories.resumes = _FailingRecordRepo(self.repositories.resumes)
        return result


async def test_a_record_that_cannot_be_written_does_not_mask_the_failure() -> None:
    session = MemorySession()
    _seed_resume(session)
    llm = FakeLLMProvider()
    llm.when(purpose="extraction").raises(RuntimeError("provider timed out"))

    # The first unit of work runs the use case; the second - opened to
    # write the failure record - is the broken one.
    opened = {"count": 0}

    def uow_factory() -> InMemoryUnitOfWork:
        opened["count"] += 1
        if opened["count"] == 1:
            return _SharedUnitOfWork(session)
        return _BrokenRecordUnitOfWork(session)

    deps = ProfileDeps(
        uow_factory=uow_factory,
        llm_factory=lambda: llm,
        embeddings_factory=None,
        ids=None,
    )
    with pytest.raises(RuntimeError, match="provider timed out"):
        await execute(_request(), deps)
