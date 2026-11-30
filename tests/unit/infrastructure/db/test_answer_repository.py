"""Unit tests for the in-memory application-answer repository.

It is the double the unit suites run on, so it must keep the SQL
repository's rules: one row per `(application, field)`, a re-plan replaces
it, an edit is scoped to its candidate, and prior answers are
candidate-edited, non-blank, employer-scoped and newest first.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.domain.common.ids import ApplicationId, CandidateId
from app.infrastructure.db.mappers.answer import ApplicationAnswerRecord
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.answer import InMemoryAnswerRepository

pytestmark = pytest.mark.unit

ME = CandidateId("answers-me")
OTHER = CandidateId("answers-other")
APP = ApplicationId("app-1")


def _record(
    *,
    field_id: str,
    value: str | None = "Yes",
    answer_id: str | None = None,
    candidate: CandidateId = ME,
    application: ApplicationId = APP,
    origin: str = "GENERATED",
    edited: bool = False,
    needs_input: bool = False,
    question: str = "Are you authorised to work?",
) -> ApplicationAnswerRecord:
    return ApplicationAnswerRecord(
        id=answer_id or f"id-{field_id}",
        candidate_id=str(candidate),
        application_id=str(application),
        field_id=field_id,
        question_text=question,
        question_type="BOOLEAN",
        value=value,
        origin=origin,
        confidence=0.9,
        needs_user_input=needs_input,
        edited_by_user=edited,
    )


@pytest.fixture
def repo() -> InMemoryAnswerRepository:
    return InMemoryAnswerRepository(MemorySession())


async def test_answers_list_by_field_for_one_application_and_candidate(
    repo: InMemoryAnswerRepository,
) -> None:
    await repo.upsert(_record(field_id="b"))
    await repo.upsert(_record(field_id="a"))
    await repo.upsert(_record(field_id="z", application=ApplicationId("app-2")))
    await repo.upsert(_record(field_id="c", candidate=OTHER))

    rows = await repo.list_for_application(candidate_id=ME, application_id=APP)

    assert [row.field_id for row in rows] == ["a", "b"]
    assert rows[0].origin == "GENERATED"
    assert rows[0].confidence == 0.9


async def test_a_replan_replaces_the_field_instead_of_duplicating_it(
    repo: InMemoryAnswerRepository,
) -> None:
    await repo.upsert(_record(field_id="a", value="Yes"))
    await repo.upsert(_record(field_id="a", value="No", answer_id="id-new"))

    [row] = await repo.list_for_application(candidate_id=ME, application_id=APP)

    assert (row.id, row.value) == ("id-new", "No")


async def test_an_edit_marks_the_answer_manual_and_clears_the_input_flag(
    repo: InMemoryAnswerRepository,
) -> None:
    await repo.upsert(_record(field_id="a", value=None, needs_input=True))

    assert await repo.update_value(answer_id="id-a", candidate_id=ME, value="Yes, in Egypt")

    [row] = await repo.list_for_application(candidate_id=ME, application_id=APP)
    assert row.value == "Yes, in Egypt"
    assert row.origin == "MANUAL"
    assert row.edited_by_user is True
    assert row.needs_user_input is False


async def test_a_blank_edit_keeps_the_input_flag(repo: InMemoryAnswerRepository) -> None:
    await repo.upsert(_record(field_id="a", value=None, needs_input=True))

    assert await repo.update_value(answer_id="id-a", candidate_id=ME, value="   ")

    [row] = await repo.list_for_application(candidate_id=ME, application_id=APP)
    assert row.needs_user_input is True


async def test_a_foreign_or_unknown_edit_changes_nothing(
    repo: InMemoryAnswerRepository,
) -> None:
    await repo.upsert(_record(field_id="a", value="Yes"))

    assert not await repo.update_value(answer_id="id-a", candidate_id=OTHER, value="Hacked")
    assert not await repo.update_value(answer_id="missing", candidate_id=ME, value="x")

    [row] = await repo.list_for_application(candidate_id=ME, application_id=APP)
    assert row.value == "Yes"
    assert row.origin == "GENERATED"


def _world(repo: InMemoryAnswerRepository) -> MemorySession:
    session: MemorySession = repo._session
    session.committed["applications"] = [
        {"id": "app-1", "candidate_id": str(ME), "job_id": "job-acme", "updated_at": "2026-11-01"},
        {"id": "app-2", "candidate_id": str(ME), "job_id": "job-acme", "updated_at": "2026-11-03"},
        {"id": "app-3", "candidate_id": str(ME), "job_id": "job-other", "updated_at": "2026-11-05"},
        {
            "id": "app-4",
            "candidate_id": str(OTHER),
            "job_id": "job-acme",
            "updated_at": "2026-11-06",
        },
    ]
    session.committed["jobs"] = [
        {
            "candidate_id": str(ME),
            "record": SimpleNamespace(id="job-acme", company_normalized="acme"),
        },
        {
            "candidate_id": str(ME),
            "record": SimpleNamespace(id="job-other", company_normalized="globex"),
        },
        {"candidate_id": str(ME), "record": None},
    ]
    return session


async def test_prior_answers_are_candidate_edited_employer_scoped_and_newest_first(
    repo: InMemoryAnswerRepository,
) -> None:
    _world(repo)
    for app, field_id, question in [
        ("app-1", "f1", "Why Acme?"),
        ("app-2", "f2", "Notice period?"),
        ("app-3", "f3", "Why Globex?"),
    ]:
        await repo.upsert(
            _record(
                field_id=field_id,
                application=ApplicationId(app),
                origin="MANUAL",
                edited=True,
                question=question,
                value=f"answer to {question}",
            )
        )
    # Not eligible: generated, blank, not edited, or another candidate's.
    await repo.upsert(_record(field_id="g1", application=ApplicationId("app-1"), edited=True))
    await repo.upsert(
        _record(
            field_id="g2",
            application=ApplicationId("app-1"),
            origin="MANUAL",
            edited=True,
            value="  ",
        )
    )
    await repo.upsert(
        _record(field_id="g3", application=ApplicationId("app-1"), origin="MANUAL", edited=False)
    )
    await repo.upsert(
        _record(
            field_id="g4",
            application=ApplicationId("app-4"),
            candidate=OTHER,
            origin="MANUAL",
            edited=True,
        )
    )

    prior = await repo.list_recent_user_answers_for_company(
        candidate_id=ME, company_normalized="acme"
    )

    assert [item.question_text for item in prior] == ["Notice period?", "Why Acme?"]
    assert prior[0].value == "answer to Notice period?"


async def test_prior_answers_honour_the_limit_and_refuse_a_blank_company(
    repo: InMemoryAnswerRepository,
) -> None:
    _world(repo)
    for app, field_id in [("app-1", "f1"), ("app-2", "f2")]:
        await repo.upsert(
            _record(
                field_id=field_id,
                application=ApplicationId(app),
                origin="MANUAL",
                edited=True,
                question=f"q-{field_id}",
            )
        )

    one = await repo.list_recent_user_answers_for_company(
        candidate_id=ME, company_normalized="acme", limit=1
    )
    none = await repo.list_recent_user_answers_for_company(
        candidate_id=ME, company_normalized="acme", limit=0
    )
    blank = await repo.list_recent_user_answers_for_company(
        candidate_id=ME, company_normalized="   "
    )

    assert [item.question_text for item in one] == ["q-f2"]
    assert none == ()
    assert blank == ()
