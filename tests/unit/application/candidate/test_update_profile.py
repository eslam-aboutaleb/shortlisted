"""The candidate's own corrections to their extracted profile.

Nothing here is defensive plumbing: each test pins one rule that
makes the write safe. The profile keeps the resume it was
extracted from, a fact edit cannot re-point the passage a claim is
grounded in, and every write is scoped to the candidate the
principal names - an id that is someone else's is the same "not
found" as an id that was never issued.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import TracebackType
from typing import Self

import pytest

from app.application.candidate.update_profile import (
    FactEdits,
    ProfileEdits,
    delete_fact,
    update_fact,
    update_profile,
)
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.career_fact import (
    InMemoryCareerFactRepository,
)
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("cand-1")
OTHER = CandidateId("cand-2")
RESUME_ID = ResumeId("resume-1")
FACT_ID = FactId("fact-1")


class _DurableUow(InMemoryUnitOfWork):
    """An in-memory UoW whose committed rows outlive its transaction.

    `InMemoryUnitOfWork` builds a fresh session per transaction, so a
    single `async with` proves a write happened but not that it is
    durable - and durability is the whole subject here, since the bug
    this replaces was an edit that lived only in a browser tab.
    """

    def __init__(self, shared: MemorySession) -> None:
        super().__init__()
        self._shared = shared

    async def __aenter__(self) -> Self:
        result = await super().__aenter__()
        for table, rows in self._shared.committed.items():
            self.session.committed.setdefault(table, []).extend(rows)
        return result

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        session = self._session
        await super().__aexit__(exc_type, exc, tb)
        # Rollback already discarded anything uncommitted, so whatever
        # is left in the session is durable.
        if session is not None:
            self._shared.committed = {
                table: list(rows) for table, rows in session.committed.items()
            }


def _profile() -> CandidateProfile:
    return CandidateProfile(
        candidate_id=CANDIDATE,
        full_name="Salma El-Sayed",
        email="salma.el-sayed@example.com",
        phone="+20 100 123 4567",
        location_city="Cairo",
        location_country="Egypt",
        headline="Backend engineer",
        summary="Builds ingestion pipelines.",
        links=("https://github.com/salma-el-sayed",),
        original_resume_id=RESUME_ID,
        extracted_at=datetime(2026, 1, 15, tzinfo=UTC),
    )


def _fact() -> CareerFact:
    return CareerFact(
        id=FACT_ID,
        candidate_id=CANDIDATE,
        category=FactCategory.EXPERIENCE,
        title="Senior backend engineer",
        organization="Example Labs",
        description="Led the CV ingestion pipeline.",
        started_on=date(2023, 1, 1),
        ended_on=date(2024, 6, 30),
        months_duration=18,
        origin=FactOrigin.CV,
        confidence=0.95,
        evidence=(
            EvidenceSpan(
                source_id=str(RESUME_ID),
                source_kind=EvidenceKind.CV_TEXT,
                start=12,
                end=120,
                excerpt="Senior backend engineer at Example Labs",
                section="experience",
            ),
        ),
        allowed_for_application=True,
        is_current=False,
    )


@asynccontextmanager
async def _extracted() -> AsyncIterator[InMemoryUnitOfWork]:
    """One transaction holding one extracted profile and one fact."""
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.candidate_profiles.upsert(_profile())
        await uow.repositories.career_facts.add(_fact())
        await uow.commit()
        yield uow


def _edits(**overrides: object) -> ProfileEdits:
    """A full replacement of the editable fields, with a few changed."""
    fields: dict[str, object] = {
        "full_name": "Salma El-Sayed",
        "email": "salma.el-sayed@example.com",
        "phone": "+20 100 123 4567",
        "location_city": "Cairo",
        "location_country": "Egypt",
        "headline": "Backend engineer",
        "summary": "Builds ingestion pipelines.",
        "links": ("https://github.com/salma-el-sayed",),
    }
    fields.update(overrides)
    links = fields["links"]
    return ProfileEdits(
        full_name=str(fields["full_name"]),
        email=str(fields["email"]),
        phone=_optional(fields["phone"]),
        location_city=_optional(fields["location_city"]),
        location_country=_optional(fields["location_country"]),
        headline=_optional(fields["headline"]),
        summary=_optional(fields["summary"]),
        links=() if links is None else tuple(str(link) for link in links),  # type: ignore[call-overload]
    )


def _optional(value: object) -> str | None:
    return None if value is None else str(value)


# -- the profile write -----------------------------------------------------


async def test_a_profile_edit_replaces_the_editable_fields() -> None:
    async with _extracted() as uow:
        updated = await update_profile(
            uow=uow,
            candidate_id=CANDIDATE,
            edits=_edits(
                full_name="  Salma Elsayed  ",
                headline="Staff backend engineer",
                summary=None,
                links=(),
            ),
        )
        assert updated is not None
        assert updated.full_name == "Salma Elsayed"
        assert updated.headline == "Staff backend engineer"
        assert updated.summary is None
        assert updated.links == ()


async def test_a_fact_edit_is_durable() -> None:
    """The stored fact, read in a later transaction, carries the edit.

    The bug this replaces: the edit existed only in the client, so a
    reload showed the extracted value and the backend never saw it.

    Facts rather than the profile carry this one, because the in-memory
    profile store appends on every `upsert` and reads back the first row
    it wrote. A profile edit's durability is the SQL repository's
    `upsert` replacing its row, which the integration suite holds to.
    """
    session = MemorySession()
    async with _DurableUow(session) as seed:
        assert seed.repositories is not None
        await seed.repositories.career_facts.add(_fact())
        await seed.commit()
    async with _DurableUow(session) as write:
        updated = await update_fact(
            uow=write,
            candidate_id=CANDIDATE,
            fact_id=FACT_ID,
            edits=FactEdits(title="Staff backend engineer"),
        )
        assert updated is not None
    async with _DurableUow(session) as read_back:
        assert read_back.repositories is not None
        stored = await read_back.repositories.career_facts.get(
            FACT_ID, candidate_id=CANDIDATE
        )
        assert stored is not None
        assert stored.title == "Staff backend engineer"


async def test_a_profile_edit_keeps_the_resume_it_was_extracted_from() -> None:
    """An edit must not re-point a profile at a document it did not come from."""
    async with _extracted() as uow:
        updated = await update_profile(uow=uow, candidate_id=CANDIDATE, edits=_edits())
        assert updated is not None
        assert updated.original_resume_id == RESUME_ID
        # The extraction timestamp is copied, not stamped: a correction
        # does not pretend to be a re-extraction.
        assert updated.extracted_at is not None


async def test_a_blank_name_is_refused() -> None:
    async with _extracted() as uow:
        with pytest.raises(PermanentError) as excinfo:
            await update_profile(
                uow=uow,
                candidate_id=CANDIDATE,
                edits=_edits(full_name="   "),
            )
    assert excinfo.value.details == {"field": "full_name"}


async def test_a_blank_email_is_refused() -> None:
    async with _extracted() as uow:
        with pytest.raises(PermanentError) as excinfo:
            await update_profile(
                uow=uow, candidate_id=CANDIDATE, edits=_edits(email="")
            )
    assert excinfo.value.details == {"field": "email"}


async def test_an_unextracted_profile_is_not_created_by_a_write() -> None:
    async with InMemoryUnitOfWork() as uow:
        assert (
            await update_profile(uow=uow, candidate_id=CANDIDATE, edits=_edits())
            is None
        )


# -- the fact write --------------------------------------------------------


async def test_a_fact_edit_only_changes_the_fields_the_request_carried() -> None:
    async with _extracted() as uow:
        updated = await update_fact(
            uow=uow,
            candidate_id=CANDIDATE,
            fact_id=FACT_ID,
            edits=FactEdits(title="Staff backend engineer", organization=""),
        )
        assert updated is not None
        assert updated.title == "Staff backend engineer"
        # A cleared field is cleared; an un-supplied one is untouched.
        assert updated.organization is None
        assert updated.description == "Led the CV ingestion pipeline."
        assert updated.months_duration == 18
        assert updated.started_on == date(2023, 1, 1)


async def test_a_fact_edit_never_touches_the_evidence_or_its_provenance() -> None:
    """The evidence store is what makes the answer engine trustworthy."""
    async with _extracted() as uow:
        updated = await update_fact(
            uow=uow,
            candidate_id=CANDIDATE,
            fact_id=FACT_ID,
            edits=FactEdits(
                description="A paraphrase with none of the original words in it"
            ),
        )
        assert updated is not None
        assert updated.origin is FactOrigin.CV
        assert updated.confidence == 0.95
        assert updated.category is FactCategory.EXPERIENCE
        assert [(span.excerpt, span.start, span.end) for span in updated.evidence] == [
            ("Senior backend engineer at Example Labs", 12, 120)
        ]
        # And the row agrees, so the next read cannot disagree.
        stored = await uow.repositories.career_facts.get(
            FACT_ID, candidate_id=CANDIDATE
        )
        assert stored is not None
        assert stored.evidence == updated.evidence
        assert stored.origin is FactOrigin.CV
        assert stored.confidence == 0.95


async def test_a_fact_refusal_survives_a_patch() -> None:
    """`allowed_for_application` is the candidate's to set."""
    async with _extracted() as uow:
        updated = await update_fact(
            uow=uow,
            candidate_id=CANDIDATE,
            fact_id=FACT_ID,
            edits=FactEdits(allowed_for_application=False),
        )
        assert updated is not None
        assert updated.allowed_for_application is False
        stored = await uow.repositories.career_facts.get(
            FACT_ID, candidate_id=CANDIDATE
        )
        assert stored is not None
        assert stored.allowed_for_application is False


async def test_a_fact_with_no_title_is_refused_by_the_domain() -> None:
    async with _extracted() as uow:
        with pytest.raises(PermanentError):
            await update_fact(
                uow=uow,
                candidate_id=CANDIDATE,
                fact_id=FACT_ID,
                edits=FactEdits(title="  "),
            )


async def test_a_fact_that_ends_before_it_starts_is_refused_by_the_domain() -> None:
    async with _extracted() as uow:
        with pytest.raises(PermanentError):
            await update_fact(
                uow=uow,
                candidate_id=CANDIDATE,
                fact_id=FACT_ID,
                edits=FactEdits(
                    started_on=date(2024, 6, 30), ended_on=date(2024, 1, 1)
                ),
            )


# -- scoping ---------------------------------------------------------------


async def test_a_fact_belonging_to_another_candidate_is_not_writable() -> None:
    async with _extracted() as uow:
        updated = await update_fact(
            uow=uow,
            candidate_id=OTHER,
            fact_id=FACT_ID,
            edits=FactEdits(title="Someone else's role"),
        )
        assert updated is None
        stored = await uow.repositories.career_facts.get(
            FACT_ID, candidate_id=CANDIDATE
        )
        assert stored is not None
        assert stored.title == "Senior backend engineer"


async def test_an_unknown_fact_id_is_not_found() -> None:
    async with _extracted() as uow:
        updated = await update_fact(
            uow=uow,
            candidate_id=CANDIDATE,
            fact_id=FactId("fact-not-issued"),
            edits=FactEdits(title="A role that was never stored"),
        )
        assert updated is None


# -- the deliberate delete -------------------------------------------------


async def test_a_fact_delete_stops_it_grounding_answers() -> None:
    async with _extracted() as uow:
        assert (
            await delete_fact(uow=uow, candidate_id=CANDIDATE, fact_id=FACT_ID) is True
        )
        assert (
            await uow.repositories.career_facts.list_for_candidate(
                candidate_id=CANDIDATE
            )
            == []
        )


async def test_a_fact_delete_is_scoped_to_the_candidate() -> None:
    async with _extracted() as uow:
        assert await delete_fact(uow=uow, candidate_id=OTHER, fact_id=FACT_ID) is False
        assert (
            len(
                await uow.repositories.career_facts.list_for_candidate(
                    candidate_id=CANDIDATE,
                )
            )
            == 1
        )


async def test_deleting_an_unknown_fact_reports_that_nothing_was_removed() -> None:
    async with _extracted() as uow:
        assert (
            await delete_fact(uow=uow, candidate_id=CANDIDATE, fact_id=FactId("fact-x"))
            is False
        )


# -- the repositories behind the writes ------------------------------------


async def test_an_in_memory_update_keeps_the_resume_the_fact_came_from() -> None:
    """`resume_id` would orphan a fact from its CV, so a rewrite keeps it."""
    session = MemorySession()
    facts = InMemoryCareerFactRepository(session)
    await facts.add(_fact())
    await session.commit()
    session.committed["career_facts"][0]["resume_id"] = str(RESUME_ID)

    updated = await facts.update(_fact(), candidate_id=CANDIDATE)

    assert updated is not None
    assert session.committed["career_facts"][0]["resume_id"] == str(RESUME_ID)


async def test_an_in_memory_update_of_another_candidates_fact_returns_none() -> None:
    session = MemorySession()
    facts = InMemoryCareerFactRepository(session)
    await facts.add(_fact())
    await session.commit()

    assert await facts.update(_fact(), candidate_id=OTHER) is None
    assert await facts.get(FACT_ID, candidate_id=CANDIDATE) is not None


async def test_an_in_memory_delete_of_another_candidates_fact_removes_nothing() -> None:
    session = MemorySession()
    facts = InMemoryCareerFactRepository(session)
    await facts.add(_fact())
    await session.commit()

    assert await facts.delete(FACT_ID, candidate_id=OTHER) == 0
    assert await facts.get(FACT_ID, candidate_id=CANDIDATE) is not None
    assert await facts.delete(FACT_ID, candidate_id=CANDIDATE) == 1
    assert await facts.get(FACT_ID, candidate_id=CANDIDATE) is None
