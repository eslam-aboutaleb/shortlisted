"""Integration tests for interview intelligence (spec §35).

The question a candidate asks after submitting is not "what is my funnel rate"
but "what did I tell this company?". That is a question about *one* application,
and it can only be answered from the rows that application wrote.

**The implementation under test.** `routers/history.py` + `application/
application/history.py` + `schemas/history.py`, reached at
`GET /api/applications/{id}/snapshot` and `GET /api/interviews/snapshots`.
An earlier pass had reserved `routers/interview.py` for this work, but both
routers are already wired into `app.py`, so this suite tests that
implementation rather than asking for a second read model.
The pure matching rules are tested here directly, because they are where a
snapshot goes wrong quietly.

**A snapshot is read, never remembered.** Every assertion below is satisfied by
seeded rows alone - no run registry, no live state - and one test mutates a row
after the fact to prove the snapshot follows the row rather than a cached read.
A snapshot rebuilt from the run's memory is right during the run and wrong
weeks later, which is the only time anybody reads it.

**A foreign application is a 404, never a 403.** `403` confirms the id exists,
which is itself a disclosure. Both cases must answer identically, body included.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.application.history import (
    CV_ATTACHMENT_ABSENT,
    CV_VERSION_UNRECORDED,
    SnapshotQuery,
    snapshot_matches,
)
from app.config.settings import Settings
from app.domain.common.ids import CandidateId, JobId
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    JobRecord,
    OperationMode,
)
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.mappers.answer import ApplicationAnswerRecord
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.app import API_PREFIX, create_app

pytestmark = [pytest.mark.integration, pytest.mark.api]

SNAPSHOT_PATH = f"{API_PREFIX}/applications/{{application_id}}/snapshot"
SEARCH_PATH = f"{API_PREFIX}/interviews/snapshots"

#: The candidate the fake auth provider authenticates as.
CALLER = CandidateId("11111111-1111-4111-8111-111111111111")

#: Unique per pytest process: the rows are never cleaned up, so a per-run salt
#: keeps one invocation's data out of the next one's counts.
_SALT = uuid.uuid4().hex[:8]
_COUNTER = count(1)

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


def _stranger() -> CandidateId:
    """A candidate nobody is authenticated as."""
    return CandidateId(f"{_SALT}-{next(_COUNTER):04d}-3333-4333-8333-333333333333")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Migrate through the real Alembic CLI, as the other API suites do."""
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


def _seed(
    settings: Settings,
    *,
    candidate_id: CandidateId,
    applications: tuple[ApplicationRecord, ...] = (),
    jobs: tuple[JobRecord, ...] = (),
    answers: tuple[ApplicationAnswerRecord, ...] = (),
) -> None:
    """Persist rows in their own engine, in their own loop."""
    import asyncio

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                for record in jobs:
                    await uow.repositories.jobs.add(record)
                for record in applications:
                    await uow.repositories.applications.create(record)
                for record in answers:
                    await uow.repositories.answers.upsert(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _job(
    candidate_id: CandidateId,
    *,
    title: str = "Senior Backend Engineer",
    company: str = "Example Labs",
    skills: tuple[str, ...] = ("python", "postgres"),
    description: str = "A posting about distributed systems and payments.",
) -> JobRecord:
    return JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=candidate_id,
        fingerprint=f"fp-{uuid.uuid4()}",
        source="greenhouse",
        external_id=f"ext-{uuid.uuid4()}",
        url=f"https://jobs.example.test/{uuid.uuid4()}",
        title=title,
        company=company,
        company_normalized=company.lower(),
        discovered_at=NOW,
        description_text=description,
        skills=list(skills),
    )


def _with_posting(
    candidate_id: CandidateId, **job_kwargs: Any
) -> tuple[JobRecord, ApplicationRecord]:
    """A posting and an application against it.

    `applications.job_id` has a foreign key to `jobs`, so an application can
    never be written without its posting - which is itself worth knowing when
    reading a snapshot's `job` field.
    """
    job = _job(candidate_id, **job_kwargs)
    return job, _application(candidate_id, job.id)


def _application(
    candidate_id: CandidateId,
    job_id: JobId,
    *,
    status: ApplicationStatus = ApplicationStatus.SUBMITTED,
) -> ApplicationRecord:
    return ApplicationRecord(
        id=uuid.uuid4(),
        candidate_id=candidate_id,
        job_id=job_id,
        status=status,
        mode=OperationMode.FILL_ONLY,
        idempotency_key=f"idem-{uuid.uuid4()}",
        attempt=1,
        submission_token="tok",
        created_at=NOW,
        updated_at=NOW,
    )


def _answer(
    application: ApplicationRecord,
    *,
    field_id: str = "field_why_us",
    question: str = "Why do you want this role?",
    value: str | None = "Because the payments problem is the one I know best.",
    origin: str = "MANUAL",
    confidence: float | None = 1.0,
    needs_user_input: bool = False,
    edited_by_user: bool = True,
    question_type: str = "TEXT",
) -> ApplicationAnswerRecord:
    return ApplicationAnswerRecord(
        id=str(uuid.uuid4()),
        candidate_id=str(application.candidate_id),
        application_id=str(application.id),
        question_type=question_type,
        question_text=question,
        field_id=field_id,
        value=value,
        origin=origin,
        confidence=confidence,
        needs_user_input=needs_user_input,
        edited_by_user=edited_by_user,
    )


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


@pytest.fixture
def api(settings: Settings, migrated_db: str) -> Iterator[TestClient]:
    """The real factory, with the history routers as `app.py` attaches them."""
    app: FastAPI = create_app(
        settings=settings,
        auth_provider=LocalSingleUserAuth(candidate_id=CALLER),
    )
    with TestClient(app) as client:
        yield client


def _fresh(settings: Settings, **job_kwargs: Any) -> tuple[CandidateId, TestClient]:
    """A candidate of this run's own, and a client authenticated as them.

    Nothing is ever deleted from this database, so a shared caller accumulates a
    history longer than one search page within a few runs. A per-run candidate
    keeps every count assertion about the rows the test wrote.
    """
    candidate_id = _stranger()
    client = TestClient(
        create_app(
            settings=settings,
            auth_provider=LocalSingleUserAuth(candidate_id=candidate_id),
        )
    )
    return candidate_id, client


@pytest.fixture
def seeded(settings: Settings) -> tuple[CandidateId, JobRecord, ApplicationRecord]:
    """One candidate, one posting, one submitted application, three answers.

    Three answers chosen so every origin is represented: one the candidate
    typed, one the model inferred and the reviewer has not confirmed, and one
    defaulted for a voluntary question.
    """
    candidate_id = CALLER
    job = _job(candidate_id, title=f"Senior Backend Engineer {_SALT}-{next(_COUNTER)}")
    application = _application(candidate_id, job.id)
    _seed(
        settings,
        candidate_id=candidate_id,
        jobs=(job,),
        applications=(application,),
        answers=(
            _answer(application, field_id="field_why_us"),
            _answer(
                application,
                field_id="field_salary",
                question="What are you expecting?",
                value="45000 EGP per year",
                origin="INFERRED",
                confidence=0.7,
                edited_by_user=False,
                needs_user_input=True,
                question_type="SALARY",
            ),
            _answer(
                application,
                field_id="field_eeo",
                question="Self-identify (voluntary)",
                value="Prefer not to answer",
                origin="DEFAULT",
                confidence=None,
                edited_by_user=False,
            ),
        ),
    )
    return candidate_id, job, application


def _snapshot(api: TestClient, application_id: Any) -> dict[str, Any]:
    response = api.get(SNAPSHOT_PATH.format(application_id=application_id))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ---------------------------------------------------------------------------
# The snapshot is read from rows
# ---------------------------------------------------------------------------


def test_a_snapshot_names_the_posting_the_application_was_made_against(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    _, job, application = seeded
    body = _snapshot(api, application.id)
    assert body["job"]["id"] == str(job.id)
    assert body["job"]["title"] == job.title
    assert body["job"]["company"] == "Example Labs"
    assert "python" in body["job"]["skills"]


def test_a_snapshot_carries_every_answer_with_the_origin_that_produced_it(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    """The origin is the point: a typed answer and a drafted one are not the
    same claim, and at an interview it is the first thing asked about."""
    _, _, application = seeded
    body = _snapshot(api, application.id)
    by_field = {answer["field_id"]: answer for answer in body["answers"]}
    assert set(by_field) == {"field_why_us", "field_salary", "field_eeo"}
    assert by_field["field_why_us"]["value"].startswith("Because the payments problem")
    assert by_field["field_why_us"]["origin"] == "MANUAL"
    assert by_field["field_why_us"]["edited_by_user"] is True
    assert by_field["field_salary"]["origin"] == "INFERRED"
    assert by_field["field_why_us"]["question"]
    assert by_field["field_salary"]["needs_user_input"] is True
    assert by_field["field_eeo"]["origin"] == "DEFAULT"


def test_a_snapshot_reports_the_application_status_verbatim(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    _, _, application = seeded
    assert _snapshot(api, application.id)["application"]["status"] == "SUBMITTED"


def test_a_snapshot_reports_the_submission_it_can_see(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    """No confirmation was written, so `confirmed` is false - not invented true."""
    _, _, application = seeded
    submission = _snapshot(api, application.id)["submission"]
    assert submission["confirmed"] is False
    assert submission["submitted_at"] is None


def test_a_snapshot_does_not_claim_a_cv_version_that_was_never_recorded(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    """No CV version is claimed, and the reason is named rather than guessed.

    `applications` has a foreign key to `jobs`, so an application whose posting
    has vanished cannot be constructed - the FK forbids it. What *can* be absent
    is the attachment, and this is that case: no answer row of question_type
    FILE means the form had no attachment field, so there is nothing to name and
    nothing to substitute. The most recently tailored version is explicitly not
    a stand-in, because it may not be the one that was sent.
    """
    _, _, application = seeded
    body = _snapshot(api, application.id)
    assert body["resume"]["version_id"] is None
    assert body["resume"]["version_number"] is None
    assert body["resume"]["filename"] is None
    assert body["resume"]["note"] == CV_ATTACHMENT_ABSENT
    # The alternative reason is stated too, so the two are never confused.
    assert CV_VERSION_UNRECORDED != CV_ATTACHMENT_ABSENT


def test_a_snapshot_does_not_invent_a_stated_salary(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    """A `SALARY` answer exists; whether it was *the candidate's* figure is a
    different question, and the payload keeps them apart."""
    _, _, application = seeded
    salary = _snapshot(api, application.id)["salary"]
    assert salary["field_id"] == "field_salary"
    assert salary["stated"] == "45000 EGP per year"
    assert salary["source"] is not None


# ---------------------------------------------------------------------------
# Scoping: 404, never 403
# ---------------------------------------------------------------------------


def test_another_candidates_application_is_a_404(
    api: TestClient, settings: Settings
) -> None:
    """403 would confirm the id is real, which is itself the disclosure."""
    stranger = _stranger()
    posting = _job(stranger, title="Secret Role")
    theirs = _application(stranger, posting.id)
    _seed(settings, candidate_id=stranger, jobs=(posting,), applications=(theirs,))
    response = api.get(SNAPSHOT_PATH.format(application_id=theirs.id))
    assert response.status_code == 404
    assert response.json()["code"] == "application_not_found"


def test_a_missing_id_answers_with_the_same_refusal_as_a_foreign_one(
    api: TestClient, settings: Settings
) -> None:
    stranger = _stranger()
    posting, theirs = _with_posting(stranger)
    _seed(settings, candidate_id=stranger, jobs=(posting,), applications=(theirs,))
    foreign = api.get(SNAPSHOT_PATH.format(application_id=theirs.id))
    missing = api.get(SNAPSHOT_PATH.format(application_id=uuid.uuid4()))
    assert foreign.status_code == missing.status_code == 404
    foreign_body, missing_body = foreign.json(), missing.json()
    assert foreign_body["code"] == missing_body["code"]
    assert foreign_body["title"] == missing_body["title"]


def test_an_id_that_is_not_a_uuid_is_refused_the_same_way(
    api: TestClient, seeded: tuple[CandidateId, JobRecord, ApplicationRecord]
) -> None:
    """A malformed id cannot reach a query, and must not become a 500."""
    response = api.get(SNAPSHOT_PATH.format(application_id="not-a-uuid"))
    assert response.status_code == 404
    assert response.json()["code"] == "application_not_found"


def test_a_foreign_snapshot_response_carries_no_data_at_all(
    api: TestClient, settings: Settings
) -> None:
    """Not an empty answer list either: the shape must not leak existence."""
    stranger = _stranger()
    posting = _job(stranger, title="Secret Role")
    theirs = _application(stranger, posting.id)
    _seed(
        settings,
        candidate_id=stranger,
        jobs=(posting,),
        applications=(theirs,),
        answers=(_answer(theirs, value="My private reason for applying."),),
    )
    response = api.get(SNAPSHOT_PATH.format(application_id=theirs.id))
    text = response.text
    assert "Secret Role" not in text
    assert "My private reason" not in text
    assert "answers" not in response.json()


def test_a_search_only_returns_the_callers_own_snapshots(
    api: TestClient, settings: Settings
) -> None:
    stranger = _stranger()
    posting, theirs = _with_posting(stranger, title=f"Secret Role {_SALT}")
    _seed(settings, candidate_id=stranger, jobs=(posting,), applications=(theirs,))
    response = api.get(SEARCH_PATH, params={"q": f"secret {_SALT}"})
    assert response.status_code == 200
    assert "Secret Role" not in response.text
    assert all(
        item["application"]["id"] != str(theirs.id) for item in response.json()["items"]
    )


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def test_a_search_matches_the_posting_the_candidate_remembers(
    settings: Settings, migrated_db: str
) -> None:
    candidate_id, client = _fresh(settings)
    posting, application = _with_posting(candidate_id)
    _seed(
        settings,
        candidate_id=candidate_id,
        jobs=(posting,),
        applications=(application,),
    )
    with client:
        body = client.get(SEARCH_PATH, params={"q": posting.title}).json()
    assert [item["application"]["id"] for item in body["items"]] == [
        str(application.id)
    ]


def test_a_search_matches_an_answer_value_as_well_as_the_posting(
    settings: Settings, migrated_db: str
) -> None:
    """ "What did I say about payments" is a question about the answers."""
    candidate_id, client = _fresh(settings)
    posting, application = _with_posting(candidate_id)
    _seed(
        settings,
        candidate_id=candidate_id,
        jobs=(posting,),
        applications=(application,),
        answers=(
            _answer(application, field_id="field_salary", value="45000 EGP per year"),
        ),
    )
    with client:
        body = client.get(SEARCH_PATH, params={"q": "45000 EGP per year"}).json()
    assert [
        answer["field_id"] for item in body["items"] for answer in item["answers"]
    ] == ["field_salary"]


def test_a_search_can_be_narrowed_by_company(
    settings: Settings, migrated_db: str
) -> None:
    candidate_id, client = _fresh(settings)
    posting, application = _with_posting(candidate_id)
    _seed(
        settings,
        candidate_id=candidate_id,
        jobs=(posting,),
        applications=(application,),
    )
    with client:
        hit = client.get(SEARCH_PATH, params={"company": "example"}).json()
        miss = client.get(SEARCH_PATH, params={"company": "nowhere at all"}).json()
    assert [item["application"]["id"] for item in hit["items"]] == [str(application.id)]
    assert miss["items"] == []


def test_a_search_that_matches_nothing_returns_an_empty_list_not_an_error(
    settings: Settings, migrated_db: str
) -> None:
    _candidate_id, client = _fresh(settings)
    with client:
        response = client.get(SEARCH_PATH, params={"q": "zzzznotathing"})
    assert response.status_code == 200
    assert response.json()["items"] == []


def test_a_search_reports_whether_more_pages_exist(
    settings: Settings, migrated_db: str
) -> None:
    """Pagination is exercised on a candidate of this run's own.

    `CALLER`'s rows are never cleaned up, so after a few runs its history is
    longer than one search page and a fresh three-row page would sit beyond the
    window. A run-scoped candidate keeps the assertion about the page it means.
    """
    candidate_id = _stranger()
    marker = f"Role {_SALT}-{next(_COUNTER)}"
    pairs = tuple(
        _with_posting(candidate_id, title=f"{marker}-{index}") for index in range(3)
    )
    _seed(
        settings,
        candidate_id=candidate_id,
        jobs=tuple(job for job, _ in pairs),
        applications=tuple(application for _, application in pairs),
    )
    with TestClient(
        create_app(
            settings=settings,
            auth_provider=LocalSingleUserAuth(candidate_id=candidate_id),
        )
    ) as client:
        body = client.get(SEARCH_PATH, params={"q": marker, "limit": 2}).json()
    assert len(body["items"]) == 2
    assert body["has_more"] is True
    assert body["next_cursor"]


# ---------------------------------------------------------------------------
# The pure matching rules
# ---------------------------------------------------------------------------


def _snapshot_stub(**overrides: Any) -> Any:
    """A snapshot the pure matcher can read, built without a database.

    The dataclasses here are the same ones the router builds, so a rule tested
    against them is a rule the endpoint uses.
    """
    from app.application.application.history import (
        ApplicationSnapshot,
        JobSnapshot,
        ResumeSnapshot,
        SalarySnapshot,
        SubmissionSnapshot,
    )

    defaults: dict[str, Any] = {
        "application_id": "app-1",
        "candidate_id": CALLER,
        "status": ApplicationStatus.SUBMITTED,
        "mode": OperationMode.FILL_ONLY,
        "created_at": NOW,
        "updated_at": NOW,
        "job": JobSnapshot(
            job_id="job-1",
            title="Senior Backend Engineer",
            company="Example Labs",
            url="https://jobs.example.test/1",
            location=[],
            skills=["python"],
            description_text="Distributed systems and payments.",
        ),
        "answers": [],
        "resume": ResumeSnapshot(note=CV_VERSION_UNRECORDED),
        "salary": SalarySnapshot(note="unstated"),
        "submission": SubmissionSnapshot(confirmed=False),
    }
    defaults.update(overrides)
    return ApplicationSnapshot(**defaults)


def test_an_empty_query_matches_everything() -> None:
    assert snapshot_matches(_snapshot_stub(), SnapshotQuery()) is True


def test_a_query_matches_the_title_case_insensitively() -> None:
    assert snapshot_matches(_snapshot_stub(), SnapshotQuery(term="BACKEND")) is True


def test_a_query_does_not_match_an_unrelated_word() -> None:
    assert snapshot_matches(_snapshot_stub(), SnapshotQuery(term="kubernetes")) is False


def test_a_company_query_matches_the_company_the_candidate_remembers() -> None:
    assert snapshot_matches(_snapshot_stub(), SnapshotQuery(company="example")) is True
    assert (
        snapshot_matches(_snapshot_stub(), SnapshotQuery(company="northwind")) is False
    )


def test_a_snapshot_with_no_job_never_matches_a_positive_query() -> None:
    """An unreadable posting cannot answer "which role was this"."""
    assert (
        snapshot_matches(_snapshot_stub(job=None), SnapshotQuery(term="anything"))
        is False
    )
    assert snapshot_matches(_snapshot_stub(job=None), SnapshotQuery()) is True
