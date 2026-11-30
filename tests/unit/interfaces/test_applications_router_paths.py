"""The application endpoints' refusal, replay and recovery paths.

The integration suite (`tests/integration/test_applications_api.py`) pins the
happy paths against real Postgres. What is pinned here is the other half of
the same contract, on the same router and the same run registry, over the
in-memory unit of work:

* an id that is not the candidate's is one indistinguishable 404 on every
  endpoint, never a 500 and never a different answer for "not yours";
* a step that needs something the application does not have - an open run to
  pause, a filled form to submit, a confirmation to read - refuses by name
  instead of half-doing it;
* the candidate's own status decisions (skip, fail, retry) go through the
  state machine's table, and a replayed confirm answers as a duplicate;
* a screenshot travels as a signed, expiring, candidate-scoped capability,
  and the bytes are typed from what they are rather than what a link claims.

The browser is never opened here: every path either refuses before a run
exists or reads what a run left behind.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.application.answers.review import ReviewOutcome
from app.application.application.interrupts import HmacTokenSigner
from app.config.settings import Settings
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import (
    ApplicationRecord,
    ApplicationStatus,
    OperationMode,
    Principal,
)
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.observability import metrics
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import applications
from app.interfaces.api.routers.deps import get_principal

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-router-paths")
OTHER_CANDIDATE = CandidateId("candidate-somebody-else")
NOW = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)
SIGNING_KEY = b"k" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-pixels"


def _record(
    application_id: str,
    *,
    status: ApplicationStatus = ApplicationStatus.READY_FOR_REVIEW,
    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT,
    submitted_at: datetime | None = None,
    evidence: dict | None = None,
) -> ApplicationRecord:
    return ApplicationRecord(
        id=ApplicationId(application_id),
        candidate_id=CANDIDATE,
        job_id=JobId("job-1"),
        status=status,
        mode=mode,
        idempotency_key=f"key-{application_id}",
        attempt=1,
        submission_token=f"token-{application_id}",
        created_at=NOW,
        updated_at=NOW,
        submitted_at=submitted_at,
        confirmation_evidence=evidence,
    )


class RecordingLease:
    """The per-application browser lease, without a database behind it.

    The lease is the row that stops two workers driving one application's
    browser. Nothing here opens a browser, so the row is not what is under
    test: what is under test is that a refusal comes back before one would.
    """

    def __init__(self, engine) -> None:
        self.engine = engine
        self.acquired: list[tuple[str, str, str]] = []
        self.released: list[tuple[str, str, str]] = []

    async def acquire(self, application_id: str, candidate_id: str, worker_id: str) -> bool:
        self.acquired.append((application_id, candidate_id, worker_id))
        return True

    async def release(self, application_id: str, candidate_id: str, worker_id: str) -> None:
        self.released.append((application_id, candidate_id, worker_id))


class StoredObjects:
    """A storage double that only answers with the bytes it was given."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.reads: list[tuple[str, str]] = []

    async def get(self, object_id: str, *, owner: CandidateId) -> bytes:
        self.reads.append((object_id, str(owner)))
        return self.data


@pytest.fixture(autouse=True)
def _lease(monkeypatch):
    from app.infrastructure.browser import execution_lease

    monkeypatch.setattr(execution_lease, "SqlBrowserExecutionLease", RecordingLease)


def harness():
    shared = MemorySession()

    class LiveMemoryUnitOfWork(InMemoryUnitOfWork):
        async def __aenter__(self):
            await super().__aenter__()
            self._session = shared
            self.repositories = self._build_repositories(shared)
            return self

    def factory():
        return LiveMemoryUnitOfWork()

    principal = Principal(candidate_id=CANDIDATE, is_local=True)
    app = FastAPI()
    app.state.event_bus = InProcessEventBus()
    app.state.settings = Settings()
    app.state.run_registry = applications.RunRegistry()
    app.state.storage = StoredObjects(PNG)
    app.include_router(applications.router)
    app.dependency_overrides[get_principal] = lambda: principal
    app.dependency_overrides[applications.get_uow] = factory
    app.dependency_overrides[applications.get_clock] = lambda: FrozenClock(NOW)
    app.dependency_overrides[applications.get_signer] = lambda: HmacTokenSigner(SIGNING_KEY)
    app.dependency_overrides[applications.get_storage] = lambda: app.state.storage
    register_exception_handlers(app)
    return app, factory


async def seed(factory, *records: ApplicationRecord) -> None:
    async with factory() as uow:
        for record in records:
            await uow.repositories.applications.create(record)
        await uow.commit()


def client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


UNKNOWN = str(uuid.uuid4())

ENDPOINTS = [
    ("GET", "/applications/{id}", None),
    ("GET", "/applications/{id}/next-tool", None),
    ("GET", "/applications/{id}/confirmation", None),
    ("POST", "/applications/{id}/start", None),
    ("POST", "/applications/{id}/pause", None),
    ("POST", "/applications/{id}/resume", {"token": "a-token"}),
    ("GET", "/applications/{id}/answers", None),
    ("PUT", "/applications/{id}/answers", {"answers": {"full_name": "Jane Candidate"}}),
    ("PATCH", "/applications/{id}/answers/answer-1", {"value": "Jane Candidate"}),
    ("POST", "/applications/{id}/approve", {"approved": False}),
    ("POST", "/applications/{id}/skip", {"reason": "not a fit"}),
    ("POST", "/applications/{id}/fail", {"reason": "the employer withdrew the role"}),
    ("POST", "/applications/{id}/retry", {}),
    (
        "POST",
        "/applications/{id}/confirm-submission",
        {"artefact": "the employer confirmed receipt"},
    ),
    ("POST", "/applications/{id}/submit", {"authorization_id": "auth-1"}),
    ("GET", "/applications/{id}/screenshot", None),
]


@pytest.mark.parametrize(("method", "path", "payload"), ENDPOINTS)
async def test_an_application_that_is_not_the_candidates_is_one_404(method, path, payload):
    app, _ = harness()

    async with client(app) as http:
        reply = await http.request(method, path.format(id=UNKNOWN), json=payload)

    assert reply.status_code == 404, reply.text
    assert reply.json()["code"] == "application_not_found"


async def test_the_submission_preview_refuses_an_application_that_is_not_there():
    app, _ = harness()

    async with client(app) as http:
        reply = await http.get(f"/applications/{UNKNOWN}/submission-preview")

    assert reply.status_code == 422, reply.text
    assert "unavailable" in reply.text


async def test_next_tool_and_the_application_itself_read_a_real_record():
    app, factory = harness()
    await seed(factory, _record("app-known"))

    async with client(app) as http:
        tool = await http.get("/applications/app-known/next-tool")
        one = await http.get("/applications/app-known")

    assert tool.status_code == 200, tool.text
    assert tool.json()["status"] == "READY_FOR_REVIEW"
    assert tool.json()["next_tool"]["name"]
    assert one.status_code == 200, one.text
    body = one.json()
    assert body["status"] == "READY_FOR_REVIEW"
    assert body["mode"] == "REVIEW_AND_SUBMIT"
    assert body["plan"]["job_id"] == "job-1"
    assert body["plan"]["application_id"] == "app-known"
    assert body["steps_filled"] == []


async def test_a_confirmation_is_only_read_when_one_was_recorded():
    app, factory = harness()
    await seed(
        factory,
        _record("app-unconfirmed"),
        _record(
            "app-confirmed",
            status=ApplicationStatus.SUBMITTED,
            submitted_at=NOW,
            evidence={
                "url": "https://employer.test/thanks",
                "text": "Thank you for applying",
                "screenshot": "object-1",
                "captured_at": NOW.isoformat(),
            },
        ),
    )

    async with client(app) as http:
        missing = await http.get("/applications/app-unconfirmed/confirmation")
        found = await http.get("/applications/app-confirmed/confirmation")

    assert missing.status_code == 409, missing.text
    assert found.status_code == 200, found.text
    assert found.json()["url"] == "https://employer.test/thanks"
    assert found.json()["text"] == "Thank you for applying"
    assert found.json()["screenshot"] == "object-1"


async def test_pause_and_resume_name_the_run_they_need():
    app, factory = harness()
    await seed(factory, _record("app-without-a-run"))

    async with client(app) as http:
        paused = await http.post("/applications/app-without-a-run/pause")
        resumed = await http.post(
            "/applications/app-without-a-run/resume", json={"token": "a-token"}
        )

    assert paused.status_code == 422, paused.text
    assert "no open run to pause" in paused.text
    assert resumed.status_code == 422, resumed.text
    assert "no open run to resume" in resumed.text


async def test_approval_without_a_run_is_refused_rather_than_recorded():
    app, factory = harness()
    await seed(factory, _record("app-without-a-run"))

    async with client(app) as http:
        reply = await http.post("/applications/app-without-a-run/approve", json={"approved": True})

    assert reply.status_code == 422, reply.text
    assert "no open run to approve" in reply.text


async def test_answers_round_trip_and_an_unknown_answer_is_a_404():
    app, factory = harness()
    await seed(factory, _record("app-answers"))

    async with client(app) as http:
        empty = await http.get("/applications/app-answers/answers")
        written = await http.put(
            "/applications/app-answers/answers",
            json={"answers": {"full_name": "Jane Candidate", "email": "jane@example.invalid"}},
        )
        rows = written.json()["answers"]
        answer_id = next(row["id"] for row in rows if row["field_id"] == "full_name")
        unknown = await http.patch(
            "/applications/app-answers/answers/not-an-answer", json={"value": "Nobody"}
        )
        edited = await http.patch(
            f"/applications/app-answers/answers/{answer_id}",
            json={"value": "J. Candidate"},
        )

    assert empty.status_code == 200, empty.text
    assert empty.json()["answers"] == []
    assert written.status_code == 200, written.text
    assert {row["field_id"] for row in rows} == {"full_name", "email"}
    assert unknown.status_code == 404, unknown.text
    assert "not-an-answer" in unknown.text
    assert edited.status_code == 200, edited.text
    assert edited.json()["field_id"] == "full_name"
    assert edited.json()["value"] == "J. Candidate"


async def test_the_candidates_own_status_decisions_go_through_the_table():
    app, factory = harness()
    await seed(
        factory,
        _record("app-to-skip"),
        _record("app-to-fail"),
        _record("app-to-retry", status=ApplicationStatus.FAILED),
    )

    async with client(app) as http:
        skipped = await http.post("/applications/app-to-skip/skip", json={"reason": "not a fit"})
        failed = await http.post(
            "/applications/app-to-fail/fail", json={"reason": "the employer withdrew the role"}
        )
        retried = await http.post(
            "/applications/app-to-retry/retry", json={"reason": "the role reopened"}
        )

    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["status"] == "SKIPPED"
    assert skipped.json()["previous_status"] == "READY_FOR_REVIEW"
    assert skipped.json()["changed"] is True
    assert skipped.json()["reason"] == "not a fit"
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "FAILED"
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "DISCOVERED"


async def test_a_replayed_confirmation_is_a_duplicate_and_the_wrong_status_is_refused():
    app, factory = harness()
    await seed(
        factory,
        _record(
            "app-already-submitted",
            status=ApplicationStatus.SUBMITTED,
            submitted_at=NOW,
            evidence={
                "url": "https://employer.test/thanks",
                "text": "Thank you for applying",
                "screenshot": "object-1",
                "captured_at": NOW.isoformat(),
            },
        ),
        _record("app-still-in-review"),
    )

    async with client(app) as http:
        replay = await http.post(
            "/applications/app-already-submitted/confirm-submission",
            json={"artefact": "the employer's page said it went through"},
        )
        wrong_status = await http.post(
            "/applications/app-still-in-review/confirm-submission",
            json={"artefact": "the employer's page said it went through"},
        )

    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["status"] == "SUBMITTED"
    assert wrong_status.status_code == 422, wrong_status.text
    assert "SUBMISSION_UNCERTAIN" in wrong_status.text


async def test_submit_refuses_an_application_with_no_filled_form():
    app, factory = harness()
    await seed(factory, _record("app-unfilled"))

    async with client(app) as http:
        reply = await http.post(
            "/applications/app-unfilled/submit", json={"authorization_id": "auth-1"}
        )

    assert reply.status_code == 422, reply.text
    assert "no filled form to submit" in reply.text


async def test_prepare_refuses_a_job_that_is_not_the_candidates():
    app, _ = harness()

    async with client(app) as http:
        reply = await http.post(
            "/applications/prepare",
            json={
                "job_id": str(uuid.uuid4()),
                "mode": "PREPARE_ONLY",
                "idempotency_key": "prepare-unknown-job",
            },
        )

    assert reply.status_code == 422, reply.text
    assert "job was not found" in reply.text


async def test_a_job_that_is_not_the_candidates_is_named_by_the_lookup():
    _, factory = harness()
    unknown_job = str(uuid.uuid4())

    async with factory() as uow:
        with pytest.raises(PermanentError) as caught:
            await applications._job(uow, CANDIDATE, unknown_job)

    assert "does not exist for this candidate" in str(caught.value)
    assert caught.value.details == {"job_id": unknown_job}


async def test_a_screenshot_without_a_run_answers_with_no_link():
    app, factory = harness()
    await seed(factory, _record("app-no-shot"))

    async with client(app) as http:
        reply = await http.get("/applications/app-no-shot/screenshot")

    assert reply.status_code == 200, reply.text
    assert reply.json() == {
        "application_id": "app-no-shot",
        "screenshot": None,
        "expires_at": None,
    }


def _mint(payload: bytes, signer: HmacTokenSigner) -> str:
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    return f"{encoded}.{signer.sign(payload)}"


async def test_a_screenshot_link_serves_its_own_bytes_and_only_to_its_candidate():
    app, factory = harness()
    await seed(factory, _record("app-shot"))
    signer = HmacTokenSigner(SIGNING_KEY)
    expires = NOW + timedelta(minutes=5)

    good = applications._screenshot_token(
        application_id=ApplicationId("app-shot"),
        candidate_id=CANDIDATE,
        object_id="object-1",
        expires_at=expires,
        signer=signer,
    )
    foreign = applications._screenshot_token(
        application_id=ApplicationId("app-shot"),
        candidate_id=OTHER_CANDIDATE,
        object_id="object-1",
        expires_at=expires,
        signer=signer,
    )
    stale = applications._screenshot_token(
        application_id=ApplicationId("app-shot"),
        candidate_id=CANDIDATE,
        object_id="object-1",
        expires_at=NOW - timedelta(seconds=1),
        signer=signer,
    )
    gone = applications._screenshot_token(
        application_id=ApplicationId("app-deleted"),
        candidate_id=CANDIDATE,
        object_id="object-1",
        expires_at=expires,
        signer=signer,
    )

    async with client(app) as http:
        served = await http.get(f"/applications/screenshots/{good}")
        other = await http.get(f"/applications/screenshots/{foreign}")
        expired = await http.get(f"/applications/screenshots/{stale}")
        missing = await http.get(f"/applications/screenshots/{gone}")

    assert served.status_code == 200, served.text
    assert served.content == PNG
    assert served.headers["content-type"] == "image/png"
    assert served.headers["cache-control"] == "no-store"
    assert other.status_code == 422, other.text
    assert expired.status_code == 422, expired.text
    assert other.json()["detail"] == expired.json()["detail"] == "this screenshot link is not valid"
    assert missing.status_code == 404, missing.text
    assert app.state.storage.reads == [("object-1", str(CANDIDATE))]


def test_a_screenshot_grant_refuses_every_malformed_shape():
    signer = HmacTokenSigner(SIGNING_KEY)
    valid = b"st1|app-1|candidate-1|object-1|1770000000"

    refused = {
        "no separator": "justonepart",
        "not base64": "!!!!.signature",
        "not signed here": _mint(valid, HmacTokenSigner(b"other-key" * 4)),
        "not utf-8": _mint(b"\xff\xfe\xfa", signer),
        "wrong shape": _mint(b"st1|app-1|candidate-1", signer),
        "wrong version": _mint(b"st2|app-1|candidate-1|object-1|1770000000", signer),
        "not an expiry": _mint(b"st1|app-1|candidate-1|object-1|soon", signer),
    }
    for case, token in refused.items():
        with pytest.raises(PermanentError) as caught:
            applications._read_screenshot_grant(token, signer=signer)
        assert "not valid" in str(caught.value), case

    grant = applications._read_screenshot_grant(_mint(valid, signer), signer=signer)
    assert str(grant.application_id) == "app-1"
    assert str(grant.candidate_id) == "candidate-1"
    assert grant.object_id == "object-1"
    assert grant.expires_at == datetime.fromtimestamp(1770000000, tz=UTC)


def test_a_screenshot_is_typed_by_its_bytes_not_by_its_link():
    assert applications._content_type_of(PNG) == "image/png"
    assert applications._content_type_of(b"\xff\xd8\xffrest") == "image/jpeg"
    assert applications._content_type_of(b"GIF89a") == "image/gif"
    assert applications._content_type_of(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert applications._content_type_of(b"%PDF-1.7") == "application/octet-stream"


def test_the_empty_plan_is_the_plan_of_an_application_that_has_not_planned():
    plan = applications._empty_plan(_record("app-unplanned"))

    assert plan.job_id == "job-1"
    assert plan.application_id == "app-unplanned"
    assert plan.mode == "REVIEW_AND_SUBMIT"
    assert plan.fields == []


def test_a_unit_of_work_without_repositories_names_the_wiring_fault():
    with pytest.raises(PermanentError) as caught:
        applications._repositories(SimpleNamespace(repositories=None))

    assert "not active" in str(caught.value)
    assert caught.value.details == {"uow_type": "SimpleNamespace"}


def test_answer_revisions_are_counted_by_outcome():
    counter = metrics.ANSWER_REVISIONS.labels(outcome=str(ReviewOutcome.ACCEPTED))
    before = counter._value.get()

    applications._AnswerRevisions().emit(ReviewOutcome.ACCEPTED)

    assert counter._value.get() == before + 1


def test_the_verification_mailbox_needs_the_flag_and_the_credentials():
    settings = Settings()
    assert applications._verification_mailbox(settings) is None

    enabled = settings.autopilot.model_copy(
        update={"enabled": True, "gmail_verification_enabled": True}
    )
    without_credentials = settings.model_copy(update={"autopilot": enabled})
    assert applications._verification_mailbox(without_credentials) is None

    configured = settings.model_copy(
        update={
            "autopilot": enabled.model_copy(
                update={
                    "gmail_client_id": "client-id",
                    "gmail_client_secret": "client-secret",
                    "gmail_refresh_token": "refresh-token",
                }
            )
        }
    )
    assert applications._verification_mailbox(configured) is not None
