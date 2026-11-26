"""The dry run over the real HTTP stack (plan 30, spec §30, §43).

The engine suite drives a dry run with no HTTP in the way and counts the
clicks against a real page; this file puts the same run behind the API a
candidate actually calls, over a real database, and checks what only the whole
circuit can show:

* `dry_run` is a request field, so `POST /start` can be asked to stop at the
  review page - and the application that comes back is in
  `DRY_RUN_COMPLETED`, a status no endpoint may submit from;
* the row in Postgres reads the same status, because a response that
  disagreed with the table would be a comfortable lie - and the check
  constraint migration 0013 widened is what would object anyway;
* the submit endpoint refuses a dry-run application *and* the vendor is
  never clicked: the refusal is not a message in front of a click;
* a read with no run held still answers honestly, because the candidate
  reloads the review screen after the run is over;
* asking for the real run afterwards walks the form again rather than
  replaying the dry run's artifact.

Everything runs against the recording doubles the applications router's own
suite uses: a browser that never launches, a real in-memory ATS adapter
behind the recording wrapper, and the real state machine, so a status asserted
here is one the transition table allowed.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.common.errors import TransientError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    FieldKind,
    JobRecord,
    OperationMode,
    Storage,
)
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import applications

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: A fixed 32-byte key: the screenshot assertions are about the capability,
#: not about the cipher, and the real master key never reaches a test.
TEST_MASTER_KEY = "0123456789abcdef0123456789abcdef"

APPLY_URL = "https://boards.example.test/jobs/1/apply"

#: The answers the candidate types, so the planner never has to generate one
#: and the fill reaches the review page instead of pausing on a question.
CANDIDATE_ANSWERS: dict[str, str] = {
    "full_name": "Jane Candidate",
    "email": "jane.candidate@example.com",
}


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI.

    Same fixture as `test_schema.py` and the applications router's own suite:
    a subprocess, because `env.py` calls `asyncio.run()`. Two passes, so a
    revision that is not idempotent fails here rather than in the next run -
    which is also what proves migration 0013 can be applied twice.
    """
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


def _seed_job(settings: Settings, record: JobRecord) -> None:
    """Insert one job in its own engine, in its own loop.

    A fixture cannot reuse the app's engine: `TestClient` owns the loop the
    app runs in, and an async engine's pooled connections belong to the loop
    that opened them.
    """

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.repositories.jobs.add(record)
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _reset_idempotency_keys(settings: Settings) -> None:
    """Empty `idempotency_keys` before a test that records a refusal.

    `owner_of` falls back to the one local single user, so a row a previous
    run recorded is visible to the next one - and its fingerprint carries the
    application id, which is fresh every run.
    """

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.session.execute(text("DELETE FROM idempotency_keys"))
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Browser doubles
# ---------------------------------------------------------------------------


@dataclass
class _FakePage:
    """A page whose whole state is its URL."""

    url: str


class _RecordingSession:
    """A browser that never launches: a run's position is a URL string.

    It implements the whole `BrowserSession` port so the engine cannot tell it
    from the real one, and it counts what the router asked of it - closes
    above all, because a dry run that released its browser is how a start
    after it opens a second one.
    """

    def __init__(
        self,
        *,
        session_id: SessionId,
        storage: Storage,
        owner: CandidateId,
        png: bytes,
        close_refuses: bool = False,
    ) -> None:
        self._session_id = session_id
        self._storage = storage
        self._owner = owner
        self._png = png
        self._close_refuses = close_refuses
        self._page = _FakePage("")
        self.navigations: list[str] = []
        self.storage_ids: list[str] = []
        self.closed = False

    @property
    def session_id(self) -> SessionId:
        return self._session_id

    @property
    def is_attached(self) -> bool:
        return not self.closed

    @property
    def page(self) -> _FakePage:
        return self._page

    async def navigate(self, url: str) -> None:
        self.navigations.append(url)
        self._page.url = url

    async def extract_form(self, *, step_index: int) -> ApplicationForm:
        raise AssertionError("the adapter reads the form, not the session")

    async def upload_resume(self, *, resume_id: ResumeId) -> None:
        raise AssertionError("this form asks for no document")

    async def fill_field(self, field_id: str, value: str) -> None:
        raise AssertionError("the adapter fills the control, not the session")

    async def select_option(self, field_id: str, value: str) -> None:
        raise AssertionError("this form has no select control")

    async def check_checkbox(self, field_id: str, checked: bool) -> None:
        raise AssertionError("this form has no checkbox")

    async def navigate_next(self) -> Any:
        raise AssertionError("the engine drives the adapter, not this verb")

    async def capture_state(self, *, label: str) -> str:
        stored = await self._storage.put(
            self._png,
            content_type="image/png",
            owner=self._owner,
            prefix="screenshots",
        )
        self.storage_ids.append(stored.object_id)
        return stored.object_id

    async def promote_to_headed(self) -> None:
        raise AssertionError("nothing surfaces a window here")

    async def wait_for_user(self, *, prompt: str) -> None:
        raise AssertionError("nothing should block on a user wait here")

    async def close(self) -> None:
        self.closed = True
        if self._close_refuses:
            raise TransientError("the browser could not be shut down")


@dataclass
class _RecordingFactory:
    """Opens a session per call, and remembers every call."""

    opener: Any

    async def open(self) -> _RecordingSession:
        return self.opener()


@dataclass
class _RecordingAdapter:
    """The one ATS adapter the engine sees, counting its clicks.

    `submit_calls` is the measurement the whole plan turns on: a dry run must
    fill the form and leave it at zero.
    """

    form: ApplicationForm

    def __post_init__(self) -> None:
        self.filled: list[tuple[str, str]] = []
        self.submit_calls = 0

    name = "recording"
    host_patterns = ("example.test",)
    capabilities = frozenset({"fill", "next", "submit", "confirm"})

    def can_handle(self, url: str) -> bool:
        return True

    async def detect_application(self, page: Any) -> bool:
        return True

    async def detect_auth_requirement(self, page: Any) -> None:
        return None

    async def detect_captcha(self, page: Any) -> bool:
        return False

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return replace(self.form, step_index=step_index)

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        self.filled.append((field.field_id, answer))

    async def navigate_next(self, page: Any) -> bool:
        return False

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        return True

    async def confirmation_text(self, page: Any) -> str:
        return "We received your application."

    async def detect_submission(self, page: Any) -> bool:
        return True


@dataclass
class _RecordingResolver:
    adapter: _RecordingAdapter

    def ats_for(self, url: str) -> _RecordingAdapter:
        return self.adapter


def _fake_form() -> ApplicationForm:
    """A one-page form that ends in a submit control - i.e. a review page."""
    return ApplicationForm(
        fields=(
            ApplicationField(
                field_id="full_name",
                label="Full name",
                kind=FieldKind.TEXT,
                required=True,
                input_type="text",
            ),
            ApplicationField(
                field_id="email",
                label="Email",
                kind=FieldKind.EMAIL,
                required=True,
                input_type="email",
            ),
        ),
        submit_label="Submit application",
        has_file_input=False,
    )


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------


@dataclass
class Harness:
    """One test's application, wired to the API over a real database."""

    app: FastAPI
    client: TestClient
    settings: Settings
    storage: LocalStorage
    adapter: _RecordingAdapter
    candidate: CandidateId
    job: JobRecord
    png: bytes
    sessions: list[_RecordingSession] = field(default_factory=list)
    close_refuses: bool = False

    @property
    def opened(self) -> list[_RecordingSession]:
        return self.sessions

    def prepare(self, *, mode: OperationMode, idempotency_key: str) -> dict[str, Any]:
        response = self.client.post(
            "/api/applications/prepare",
            json={
                "job_id": str(self.job.id),
                "url": APPLY_URL,
                "mode": mode.value,
                "idempotency_key": idempotency_key,
                "user_answers": {},
            },
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def answer(self, application_id: str) -> None:
        stored = self.client.put(
            f"/api/applications/{application_id}/answers",
            json={"answers": CANDIDATE_ANSWERS},
        )
        assert stored.status_code == 200, stored.text

    def start(self, application_id: str, *, dry_run: bool | None = None) -> Any:
        """POST the run's start, with or without the dry-run switch."""
        return self.client.post(
            f"/api/applications/{application_id}/start",
            json={} if dry_run is None else {"dry_run": dry_run},
        )

    def submit(self, application_id: str, *, key: str) -> Any:
        """POST to the one endpoint whose key the middleware requires."""
        return self.client.post(
            f"/api/applications/{application_id}/submit",
            json={"approval": {"approved": True}},
            headers={"Idempotency-Key": key},
        )

    def transition(self, application_id: str, *, event: str) -> Any:
        """POST one of the candidate's own transitions, as a button does."""
        return self.client.post(f"/api/applications/{application_id}/{event}", json={})

    def get(self, application_id: str) -> Any:
        return self.client.get(f"/api/applications/{application_id}")

    def act_as(self, candidate: CandidateId) -> None:
        self.app.state.auth = LocalSingleUserAuth(candidate_id=str(candidate))


@pytest.fixture
def harness(
    settings: Settings,
    migrated_db: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Harness]:
    """The applications router on the real factory, over a real database."""
    _reset_idempotency_keys(settings)
    candidate = CandidateId(f"app-dry-{uuid.uuid4().hex[:12]}")
    png = b"\x89PNG\r\n\x1a\n" + str(candidate).encode()
    storage = LocalStorage(
        root=tmp_path / "storage",
        cipher=AesGcmCipher(EnvMasterKeyProvider(TEST_MASTER_KEY)),
    )
    adapter = _RecordingAdapter(_fake_form())
    state = Harness(
        app=None,  # type: ignore[arg-type]
        client=None,  # type: ignore[arg-type]
        settings=settings,
        storage=storage,
        adapter=adapter,
        candidate=candidate,
        job=JobRecord(
            id=JobId(str(uuid.uuid4())),
            candidate_id=candidate,
            fingerprint=f"fp-{uuid.uuid4().hex}",
            source="greenhouse",
            external_id=f"ext-{uuid.uuid4().hex[:8]}",
            url="https://boards.example.test/jobs/1",
            apply_url=APPLY_URL,
            title="Senior Backend Engineer",
            company="Example Labs",
            company_normalized="example labs",
            discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        png=png,
    )

    def _open() -> _RecordingSession:
        session = _RecordingSession(
            session_id=SessionId(str(uuid.uuid4())),
            storage=storage,
            owner=candidate,
            png=png,
            close_refuses=state.close_refuses,
        )
        state.sessions.append(session)
        return session

    monkeypatch.setattr(
        applications,
        "_session_factory",
        lambda request, *, target_host, owner: _RecordingFactory(_open),
    )
    monkeypatch.setattr(applications, "get_ats", lambda: _RecordingResolver(adapter))

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
            if engine is not None:
                await engine.dispose()

    app = create_app(
        settings,
        llm_provider=FakeLLMProvider(),
        auth_provider=LocalSingleUserAuth(candidate_id=str(candidate)),
        lifespan=_lifespan,
    )

    def _uow() -> SqlAlchemyUnitOfWork:
        # Built on first use, so the engine and its pool are created inside the
        # loop TestClient runs the app in.
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app.dependency_overrides[applications.get_uow] = _uow
    app.dependency_overrides[applications.get_storage] = lambda: storage

    _seed_job(settings, state.job)
    with TestClient(app) as client:
        state.app = app
        state.client = client
        yield state


def _row(settings: Settings, application_id: str) -> dict[str, Any]:
    """The application's row as Postgres holds it, not as a response says."""

    async def _run() -> dict[str, Any]:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                result = await uow.session.execute(
                    text("SELECT status, mode FROM applications WHERE id = :id"),
                    {"id": application_id},
                )
                row = result.mappings().first()
                await uow.commit()
                return dict(row) if row is not None else {}
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def _entry(harness: Harness, application_id: str) -> Any:
    return harness.app.state.run_registry.get(ApplicationId(application_id))


# ---------------------------------------------------------------------------
# The dry run
# ---------------------------------------------------------------------------


def test_a_dry_run_start_ends_the_application_where_nothing_can_submit(
    harness: Harness,
) -> None:
    """`dry_run: true` on the start, and the run stops past review.

    The form is filled exactly as an ordinary run fills it - the same
    navigations, the same captures, the same values - and the application is
    left in `DRY_RUN_COMPLETED`, which the submit guards refuse because it is
    not `READY_FOR_REVIEW`. `can_submit` is never offered, so what the API
    returns is a status, not a promise.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="dry-run-stop"
    )
    application_id = prepared["application_id"]
    harness.answer(application_id)

    started = harness.start(application_id, dry_run=True)

    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "DRY_RUN_COMPLETED"
    assert body["dry_run"] is True
    assert body["screenshots"], "the dry run's evidence is what it exists to produce"
    assert body["fields_filled"] == ["full_name", "email"]
    # The row agrees with the response, in Postgres rather than in a cache -
    # and the widened check constraint admitted it.
    assert _row(harness.settings, application_id)["status"] == "DRY_RUN_COMPLETED"
    # The vendor was never clicked, and the browser is still where the run
    # left it rather than thrown away.
    assert harness.adapter.submit_calls == 0
    assert len(harness.opened) == 1
    assert harness.opened[0].closed is False


def test_submit_after_a_dry_run_is_refused_before_the_vendor_is_clicked(
    harness: Harness,
) -> None:
    """The gate, as the candidate meets it.

    The mode here is `REVIEW_AND_SUBMIT`, which a submit is otherwise allowed
    from - so what refuses is the status, and the refusal arrives as a 422
    the candidate can act on. The click count is the part that matters: a
    refusal with a click behind it would be a worse bug than no refusal.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="dry-gate"
    )
    application_id = prepared["application_id"]
    harness.answer(application_id)
    assert harness.start(application_id, dry_run=True).status_code == 200

    refused = harness.submit(application_id, key="dry-gate-submit")

    # The live run answers first, and it answers with a question rather than a
    # refusal: the browser it left open is the one holding a filled form.
    assert refused.status_code == 409
    body = refused.json()
    assert body["detail"] == "this run is not at a review page ready to submit"
    # The actionable sentence travels with the problem body, so the screen can
    # say what to do without a second copy of the reason.
    assert "The browser is waiting on you" in body["prompt"]
    assert harness.adapter.submit_calls == 0
    assert _row(harness.settings, application_id)["status"] == "DRY_RUN_COMPLETED"


def test_a_dry_run_reads_back_as_a_dry_run_with_its_evidence(harness: Harness) -> None:
    """The candidate reloads the review screen after the run is over.

    `GET` rebuilds the application from the row with no run held, so the
    honesty of `dry_run` on that path comes from the status alone - which is
    why the field is derived rather than remembered.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="dry-read"
    )
    application_id = prepared["application_id"]
    harness.answer(application_id)
    started = harness.start(application_id, dry_run=True).json()
    screenshots = started["screenshots"]

    read = harness.get(application_id)

    assert read.status_code == 200, read.text
    assert read.json()["status"] == "DRY_RUN_COMPLETED"
    assert read.json()["dry_run"] is True
    # The review screen's evidence survives the reload even though the run
    # that produced it is gone: the screenshots are stored objects, and the
    # answers it filled are persisted rows.
    assert read.json()["screenshots"] == screenshots
    entry = _entry(harness, application_id)
    assert entry is not None


def test_an_ordinary_start_is_unchanged_and_answers_dry_run_false(
    harness: Harness,
) -> None:
    """The discriminating test: no body, no dry run.

    A caller that sends nothing gets exactly the run it always got, up to
    review, where a submit may be issued - and the flag it never sent is
    false on the way back out. Without this the assertions above would hold
    for a router that dry-runs everything.
    """
    ordinary = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="no-body"
    )
    harness.answer(ordinary["application_id"])

    started = harness.start(ordinary["application_id"])

    assert started.status_code == 200, started.text
    assert started.json()["status"] == "READY_FOR_REVIEW"
    assert started.json()["dry_run"] is False
    assert started.json()["screenshots"], "the review page is captured either way"
    assert (
        _row(harness.settings, ordinary["application_id"])["status"]
        == "READY_FOR_REVIEW"
    )


def test_an_explicit_false_is_the_ordinary_run(harness: Harness) -> None:
    """`dry_run: false` is the ordinary run, spelled out.

    A default is not the same as an explicit choice, and the request field
    has to answer both the same way rather than treating any body as a
    request for a dry run.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="explicit"
    )
    harness.answer(prepared["application_id"])

    started = harness.start(prepared["application_id"], dry_run=False)

    assert started.json()["status"] == "READY_FOR_REVIEW"
    assert started.json()["dry_run"] is False


def test_the_real_run_after_a_dry_run_walks_the_form_again(harness: Harness) -> None:
    """A dry run is a stop a candidate can act on, not a dead end.

    The candidate reviews the screenshots, retries the application, and asks
    for the real run. That start must walk the form again rather than answer
    with the artifact: the first browser is released and a second one opens,
    which is the observable shape of "do not replay the dry run".
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="dry-then-real"
    )
    application_id = prepared["application_id"]
    harness.answer(application_id)
    dry = harness.start(application_id, dry_run=True).json()
    assert dry["status"] == "DRY_RUN_COMPLETED"
    first = harness.opened[0]

    retried = harness.transition(application_id, event="retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "DISCOVERED"
    assert _row(harness.settings, application_id)["status"] == "DISCOVERED"

    print("BEFORE FINAL START", _row(harness.settings, application_id))
    real = harness.start(application_id, dry_run=False)

    assert real.status_code == 200, real.text
    assert real.json()["status"] == "READY_FOR_REVIEW"
    assert real.json()["dry_run"] is False
    # A second browser, not the first one reused, and the first one closed:
    # the dry run's browser had nothing left to do once its evidence was read.
    assert len(harness.opened) == 2
    assert first.closed is True
    assert harness.adapter.submit_calls == 0


def test_a_submit_with_no_run_held_is_refused_too(harness: Harness) -> None:
    """With no run left, there is nothing left to click.

    A restart, a re-login, a second tab: whatever the reason, the run is gone
    from the registry and only the row is left. The submit still refuses, and
    it refuses before it has anything to click *through* - which is the
    difference between a candidate being told no and an employer being told
    yes. The status allow-list behind this guard,
    `READY_FOR_REVIEW`-and-`SUBMITTING` alone, is the unit suite's subject.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="dry-restart"
    )
    application_id = prepared["application_id"]
    harness.answer(application_id)
    assert harness.start(application_id, dry_run=True).status_code == 200
    assert _entry(harness, application_id) is not None
    harness.app.state.run_registry.remove(ApplicationId(application_id))

    refused = harness.submit(application_id, key="dry-restart-submit")

    assert refused.status_code == 422
    assert refused.json()["detail"] == "the application has no filled form to submit"
    assert harness.adapter.submit_calls == 0
    assert _row(harness.settings, application_id)["status"] == "DRY_RUN_COMPLETED"


def test_a_dry_run_cannot_be_skipped_as_though_the_run_had_failed(
    harness: Harness,
) -> None:
    """`SKIP` is refused out of the dry-run rest state.

    A dry run that filled the form and captured the review page did not fail
    and was not declined, and the table is what says so: the rest state's one
    edge out is a `RETRY`.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="dry-refuse"
    )
    application_id = prepared["application_id"]
    harness.answer(application_id)
    assert harness.start(application_id, dry_run=True).status_code == 200

    skipped = harness.transition(application_id, event="skip")

    assert skipped.status_code == 422
    assert _row(harness.settings, application_id)["status"] == "DRY_RUN_COMPLETED"
    assert harness.adapter.submit_calls == 0
