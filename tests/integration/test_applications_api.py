"""Integration tests for the application endpoints (spec §30, §31, §44, §45, §53).

These run the real router on the real application factory over a real
Postgres, so what is pinned here is the endpoint contract the review
screen depends on rather than a use case's internals:

* a run the engine opened is **held**, not orphaned, so the start call
  continues the same browser instead of opening a second one;
* a retried prepare with the same idempotency key gets **the same
  answer**, because an idempotency key means "same result", not "same
  refusal" (spec §45);
* a screenshot is reachable only through a **signed, expiring,
  candidate-scoped** capability - never a bare storage object id
  (spec §30, §44);
* a manual pause returns a token `/resume` actually accepts, in
  vocabulary the rest of the system already speaks (spec §31);
* the human gate is absolute: an approval recorded on one call does
  not authorise a submit that does not carry its own (spec §30, §53).

The browser is a double and the ATS adapter is a double. This file
pins the endpoint semantics; `tests/browser/` pins the form walking
against the fake ATS server, and `tests/fake_ats/` owns those doubles.
What is substituted here is only the two things that would need a real
Chromium: the session and the adapter, both reached through the one
private seam the router builds them with.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.application.interrupts import HmacTokenSigner, PauseKind
from app.config.settings import Settings
from app.domain.application.state_machine import TRANSITIONS, ApplicationEvent
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import TransientError
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationRecord,
    ApplicationStatus,
    ApplicationStep,
    Event,
    FieldKind,
    InterruptReason,
    JobRecord,
    OperationMode,
    Storage,
)
from app.infrastructure.application.state_machine import ApplicationStateMachineAdapter
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.events.bus import InProcessEventBus
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.app import create_app
from app.interfaces.api.middleware.idempotency import (
    PREPARE_PATH,
    SEARCH_PATH,
    SUBMIT_PATTERN,
)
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

    Same fixture as `test_schema.py` and `test_job_repository.py`: a
    subprocess, because `env.py` calls `asyncio.run()`. Two passes, so a
    revision that is not idempotent fails here rather than in the next run.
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
    """Empty `idempotency_keys` before a test that records a submission.

    `owner_of` falls back to the one local single user, so a row a previous
    run recorded is visible to the next one - and its fingerprint carries
    the application id, which is fresh every run. The same reset
    `test_idempotency.py` makes, for the same reason.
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


def _count_applications(settings: Settings, candidate: CandidateId) -> int:
    """How many application rows the candidate owns."""

    async def _run() -> int:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                page = await uow.repositories.applications.list_by_status(
                    candidate_id=candidate
                )
                await uow.commit()
                return len(page.items)
        finally:
            await engine.dispose()

    return asyncio.run(_run())


# ---------------------------------------------------------------------------
# Browser doubles
# ---------------------------------------------------------------------------


class _FakePage:
    """A page whose whole state is its URL."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.values: dict[str, str] = {}

    async def evaluate(self, _script: str) -> list[dict[str, str]]:
        return [
            {"id": key, "name": key, "value": value}
            for key, value in self.values.items()
        ]


class _RecordingSession:
    """A browser that never launches: a run's position is a URL string.

    It implements the whole `BrowserSession` port so the engine cannot tell
    it from the real one, and it counts what the router asked of it -
    navigations, screenshots, promotions and closes - because "a leaked
    browser" and "a second browser" are only visible as those counts.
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
        self._close_refuses = close_refuses
        self._storage = storage
        self._owner = owner
        self._png = png
        self._page = _FakePage("")
        self.navigations: list[str] = []
        self.storage_ids: list[str] = []
        self.promoted = 0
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

    async def navigate_next(self) -> ApplicationStep | None:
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
        self.promoted += 1

    async def wait_for_user(self, *, prompt: str) -> None:
        raise AssertionError("nothing should block on a user wait here")

    async def close(self) -> None:
        self.closed = True
        if self._close_refuses:
            # What `BrowserManager.close()` really does when a browser
            # cannot be shut down cleanly, and what the submit path must
            # not let roll the submitted row back.
            raise TransientError("the browser could not be shut down")


class _RecordingFactory:
    """Opens a session per call, and remembers every call."""

    def __init__(self, opener: Any) -> None:
        self._opener = opener

    async def open(self) -> _RecordingSession:
        return self._opener()


class _RecordingAdapter:
    """The one ATS adapter the engine sees."""

    name = "recording"
    host_patterns = ("example.test",)
    capabilities = frozenset({"fill", "next", "submit", "confirm"})

    def __init__(
        self,
        form: ApplicationForm,
        *,
        confirms: bool = True,
        submits: bool = True,
    ) -> None:
        self._form = form
        self._confirms = confirms
        self._submits = submits
        self.filled: list[tuple[str, str]] = []
        self.submit_calls = 0

    def can_handle(self, url: str) -> bool:
        return True

    async def detect_application(self, page: Any) -> bool:
        return True

    async def detect_auth_requirement(self, page: Any) -> None:
        return None

    async def detect_captcha(self, page: Any) -> bool:
        return False

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return replace(self._form, step_index=step_index)

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        self.filled.append((field.field_id, answer))
        page.values[field.field_id] = answer

    async def navigate_next(self, page: Any) -> bool:
        return False

    async def submit(self, page: Any) -> bool:
        self.submit_calls += 1
        return self._submits

    async def confirmation_text(self, page: Any) -> str:
        return "We received your application."

    async def detect_submission(self, page: Any) -> bool:
        return self._confirms


class _RecordingResolver:
    def __init__(self, adapter: _RecordingAdapter) -> None:
        self._adapter = adapter

    def ats_for(self, url: str) -> _RecordingAdapter:
        return self._adapter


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
# Harness
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Harness:
    """One test's application, wired to doubles."""

    app: FastAPI
    client: TestClient
    settings: Settings
    storage: LocalStorage
    adapter: _RecordingAdapter
    candidate: CandidateId
    job: JobRecord
    png: bytes
    sessions: list[_RecordingSession] = field(default_factory=list)
    #: Set before a run is opened, so the session the run opens refuses
    #: to close - which is the shutdown `BrowserManager` really performs
    #: when a browser cannot be shut down.
    close_refuses: bool = False

    @property
    def registry(self) -> Any:
        return self.app.state.run_registry

    @property
    def opened(self) -> list[_RecordingSession]:
        return self.sessions

    def submit(
        self,
        application_id: str,
        *,
        key: str,
        body: dict[str, Any] | None = None,
    ) -> Any:
        """POST to the one endpoint whose key the middleware requires."""
        if body is None:
            body = {"approval": {"approved": True}}
            # Exercise the real preview and SQL grant path before a deliberate
            # positive submission; negative request bodies remain untouched.
            preview = self.client.get(
                f"/api/applications/{application_id}/submission-preview"
            )
            if preview.status_code == 200:
                grant = self.client.post(
                    f"/api/applications/{application_id}/approve",
                    json={
                        "approved": True,
                        "preview_token": preview.json()["preview_token"],
                    },
                )
                if grant.status_code == 200:
                    body["authorization_id"] = grant.json()["authorization_id"]
        return self.client.post(
            f"/api/applications/{application_id}/submit",
            json=body,
            headers={"Idempotency-Key": key},
        )

    def prepare(
        self,
        *,
        mode: OperationMode,
        idempotency_key: str,
        user_answers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        response = self.client.post(
            "/api/applications/prepare",
            json={
                "job_id": str(self.job.id),
                "url": APPLY_URL,
                "mode": mode.value,
                "idempotency_key": idempotency_key,
                "user_answers": user_answers or {},
            },
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def fill_to_review(self, application_id: str) -> dict[str, Any]:
        """Answer the form as the candidate, then walk it to the review page."""
        stored = self.client.put(
            f"/api/applications/{application_id}/answers",
            json={"answers": CANDIDATE_ANSWERS},
        )
        assert stored.status_code == 200, stored.text
        started = self.client.post(f"/api/applications/{application_id}/start")
        assert started.status_code == 200, started.text
        return dict(started.json())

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
    candidate = CandidateId(f"app-api-{uuid.uuid4().hex[:12]}")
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
            description_text="Build ingestion pipelines in Python and Go.",
            requirements=("Python", "PostgreSQL"),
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

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            engine = getattr(app.state, "test_engine", None)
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


def _after(instant: datetime) -> FrozenClock:
    return FrozenClock(instant)


# ---------------------------------------------------------------------------
# /prepare holds the run it opened
# ---------------------------------------------------------------------------


def test_prepare_in_a_browsing_mode_holds_the_run_it_opened(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="prepare-holds-run"
    )

    assert prepared["opened_browser"] is True
    assert len(harness.opened) == 1
    entry = harness.registry.get(ApplicationId(prepared["application_id"]))
    assert entry is not None
    assert entry.run.session is harness.opened[0]
    assert harness.opened[0].closed is False


def test_prepare_only_never_opens_a_browser(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.PREPARE_ONLY, idempotency_key="prepare-only"
    )

    assert prepared["opened_browser"] is False
    assert harness.opened == []
    assert harness.registry.get(ApplicationId(prepared["application_id"])) is None


def test_start_continues_the_browser_prepare_opened(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="prepare-then-start"
    )
    application_id = prepared["application_id"]

    started = harness.fill_to_review(application_id)

    assert started["status"] == "READY_FOR_REVIEW"
    # One browser, navigated once: the run was carried forward rather than
    # reopened and re-navigated.
    assert len(harness.opened) == 1
    assert harness.opened[0].navigations == [APPLY_URL]
    assert harness.opened[0].closed is False
    entry = harness.registry.get(ApplicationId(application_id))
    assert entry is not None
    assert entry.run.session is harness.opened[0]
    assert entry.outcome is not None


def test_a_run_held_by_prepare_answers_the_answers_endpoint(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="prepare-holds-answers"
    )

    fetched = harness.client.get(f"/api/applications/{prepared['application_id']}")

    assert fetched.status_code == 200
    assert fetched.json()["checkpoint"]["url"] == APPLY_URL


# ---------------------------------------------------------------------------
# Idempotency (spec §45)
# ---------------------------------------------------------------------------


def test_a_repeated_prepare_replays_the_same_application(harness: Harness) -> None:
    first = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="retry-me")
    assert len(harness.opened) == 1

    second = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="retry-me")

    assert second["application_id"] == first["application_id"]
    assert second["status"] == first["status"]
    assert second["mode"] == first["mode"]
    assert _count_applications(harness.settings, harness.candidate) == 1
    # The replay planned nothing, so it opened nothing.
    assert len(harness.opened) == 1


def test_a_repeated_prepare_of_a_different_job_is_refused(harness: Harness) -> None:
    harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="same-key-other-job")
    other = JobRecord(
        id=JobId(str(uuid.uuid4())),
        candidate_id=harness.candidate,
        fingerprint=f"fp-{uuid.uuid4().hex}",
        source="greenhouse",
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        url="https://boards.example.test/jobs/2",
        apply_url=APPLY_URL,
        title="Platform Engineer",
        company="Example Labs",
        company_normalized="example labs",
        discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    _seed_job(harness.settings, other)

    response = harness.client.post(
        "/api/applications/prepare",
        json={
            "job_id": str(other.id),
            "url": APPLY_URL,
            "mode": "FILL_ONLY",
            "idempotency_key": "same-key-other-job",
        },
    )

    assert response.status_code == 422
    assert _count_applications(harness.settings, harness.candidate) == 1


# ---------------------------------------------------------------------------
# Screenshots are a signed, expiring capability
# ---------------------------------------------------------------------------


def test_the_screenshot_endpoint_never_hands_out_a_storage_object_id(
    harness: Harness,
) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="shot-no-bare-id"
    )
    harness.fill_to_review(prepared["application_id"])

    response = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    )

    assert response.status_code == 200
    body = response.json()
    stored = harness.opened[0].storage_ids[-1]
    assert body["screenshot"] != stored
    assert "object_id" not in body
    assert "storage_object_id" not in body
    assert body["screenshot"].startswith("http")
    assert "/api/applications/screenshots/" in body["screenshot"]


def test_the_screenshot_url_expires(harness: Harness) -> None:
    before = datetime.now(UTC)
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-ttl")
    harness.fill_to_review(prepared["application_id"])

    body = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    ).json()
    # Read the clock again after the answer, because the window this
    # asserts is the window the *request* occupied: comparing only
    # against `before` charges the request's own latency to the TTL,
    # and a loaded machine - this suite runs beside browser builds and
    # other agents - spent more of it than the two seconds the ceiling
    # allowed, which failed a correct signature for a slow minute.
    after = datetime.now(UTC)
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert (
        before
        < expires_at
        <= after + applications.SCREENSHOT_TTL + timedelta(seconds=2)
    )


def test_the_screenshot_url_streams_the_bytes_before_it_expires(
    harness: Harness,
) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="shot-works"
    )
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    ).json()

    response = harness.client.get(body["screenshot"])

    assert response.status_code == 200
    assert response.content == harness.png
    assert response.headers["content-type"].startswith("image/png")
    assert response.headers["cache-control"] == "no-store"


def test_the_screenshot_url_is_refused_once_it_expired(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="shot-expired"
    )
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    ).json()
    expires_at = datetime.fromisoformat(body["expires_at"])
    harness.app.dependency_overrides[applications.get_clock] = lambda: _after(
        expires_at + timedelta(seconds=1)
    )

    response = harness.client.get(body["screenshot"])

    assert response.status_code == 422


def test_the_screenshot_url_is_refused_for_another_candidate(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="shot-foreign"
    )
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    ).json()
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = harness.client.get(body["screenshot"])

    assert response.status_code == 422


def test_a_tampered_screenshot_token_is_refused(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="shot-tampered"
    )
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    ).json()
    forged = body["screenshot"][:-1] + (
        "a" if not body["screenshot"].endswith("a") else "b"
    )

    response = harness.client.get(forged)

    assert response.status_code == 422


def test_the_screenshot_token_is_signed_with_the_process_master_key(
    harness: Harness,
) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="signer")
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    ).json()
    encoded, _, signature = body["screenshot"].rsplit("/", 1)[1].partition(".")
    token = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))

    # A different key must not validate it: that is what makes the URL a
    # capability this process issued rather than a guessable reference. The
    # key is the process master key, the same one resume tokens use.
    assert HmacTokenSigner(b"a-different-key").verify(token, signature) is False
    assert HmacTokenSigner(harness.settings.security.master_key.encode()).verify(
        token, signature
    )


def test_a_screenshot_is_still_candidate_scoped(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="shot-scoped"
    )
    harness.fill_to_review(prepared["application_id"])
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = harness.client.get(
        f"/api/applications/{prepared['application_id']}/screenshot"
    )

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Pause and resume (spec §31)
# ---------------------------------------------------------------------------


def test_pause_answers_in_the_ports_own_vocabulary(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="pause-vocabulary"
    )

    response = harness.client.post(
        f"/api/applications/{prepared['application_id']}/pause"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["kind"] in {kind.value for kind in PauseKind}
    assert body["reason"] in {reason.value for reason in InterruptReason}
    assert body["resume_token"].startswith("rt_")


def test_pause_surfaces_the_browser_and_names_the_position(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="pause-headed"
    )

    body = harness.client.post(
        f"/api/applications/{prepared['application_id']}/pause"
    ).json()

    assert harness.opened[0].promoted == 1
    assert body["url"] == APPLY_URL
    assert body["step_index"] == 0


def test_resume_refuses_a_token_that_is_not_the_pauses(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="resume-wrong-token"
    )
    application_id = prepared["application_id"]
    stored = harness.client.put(
        f"/api/applications/{application_id}/answers",
        json={"answers": CANDIDATE_ANSWERS},
    )
    assert stored.status_code == 200, stored.text
    pause = harness.client.post(f"/api/applications/{application_id}/pause").json()

    response = harness.client.post(
        f"/api/applications/{application_id}/resume",
        json={"token": "rt_not-the-pause" + "0" * 16},
    )

    assert response.status_code == 422
    assert pause["resume_token"] != "rt_not-the-pause" + "0" * 16


def test_resume_accepts_the_token_the_pause_returned(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="resume-right-token"
    )
    application_id = prepared["application_id"]
    stored = harness.client.put(
        f"/api/applications/{application_id}/answers",
        json={"answers": CANDIDATE_ANSWERS},
    )
    assert stored.status_code == 200, stored.text
    pause = harness.client.post(f"/api/applications/{application_id}/pause").json()

    response = harness.client.post(
        f"/api/applications/{application_id}/resume",
        json={"token": pause["resume_token"]},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "READY_FOR_REVIEW"
    # Resuming continues the paused browser; it does not open another one.
    assert len(harness.opened) == 1
    assert harness.opened[0].navigations == [APPLY_URL]


def test_a_pause_without_an_open_run_is_refused(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.PREPARE_ONLY, idempotency_key="pause-no-run"
    )

    response = harness.client.post(
        f"/api/applications/{prepared['application_id']}/pause"
    )

    assert response.status_code == 422


def test_a_replayed_resume_token_is_refused(harness: Harness) -> None:
    """A token authorises one resume, and the second is a question.

    The engine verifies the token against the pause and says nothing about
    one it has already honoured, so the router keeps the spent set. What is
    pinned here is the refusal's shape: 409 - the candidate's own browser
    is still waiting on them - rather than a re-typed one-time code or a
    second walk down a form the candidate already filled.
    """
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="resume-replay"
    )
    application_id = prepared["application_id"]
    stored = harness.client.put(
        f"/api/applications/{application_id}/answers",
        json={"answers": CANDIDATE_ANSWERS},
    )
    assert stored.status_code == 200, stored.text
    pause = harness.client.post(f"/api/applications/{application_id}/pause").json()
    first = harness.client.post(
        f"/api/applications/{application_id}/resume",
        json={"token": pause["resume_token"]},
    )
    assert first.status_code == 200, first.text

    replayed = harness.client.post(
        f"/api/applications/{application_id}/resume",
        json={"token": pause["resume_token"]},
    )

    assert replayed.status_code == 409
    assert replayed.json()["code"] == "needs_user_action"
    assert _summary(harness, application_id)["status"] == "READY_FOR_REVIEW"


def test_a_pause_after_a_spent_resume_issues_a_fresh_token(harness: Harness) -> None:
    """The consumed pause is gone from the run, so the next one is new.

    `StartedRun` carries the pause it was stopped at, and a resume that does
    not clear it keeps answering from a wall nobody is waiting on any more -
    spent token and all. A fresh `/pause` therefore mints a different token,
    and the fresh one is accepted.
    """
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="resume-fresh"
    )
    application_id = prepared["application_id"]
    stored = harness.client.put(
        f"/api/applications/{application_id}/answers",
        json={"answers": CANDIDATE_ANSWERS},
    )
    assert stored.status_code == 200, stored.text
    spent = harness.client.post(f"/api/applications/{application_id}/pause").json()
    first = harness.client.post(
        f"/api/applications/{application_id}/resume",
        json={"token": spent["resume_token"]},
    )
    assert first.status_code == 200, first.text

    fresh = harness.client.post(f"/api/applications/{application_id}/pause").json()
    second = harness.client.post(
        f"/api/applications/{application_id}/resume",
        json={"token": fresh["resume_token"]},
    )

    assert fresh["resume_token"] != spent["resume_token"]
    assert second.status_code == 200, second.text


# ---------------------------------------------------------------------------
# The human gate (spec §30, §53)
# ---------------------------------------------------------------------------


def _approved_but_not_carried(harness: Harness, key: str) -> dict[str, Any]:
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key=key
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)
    preview = harness.client.get(
        f"/api/applications/{application_id}/submission-preview"
    )
    assert preview.status_code == 200, preview.text
    approved = harness.client.post(
        f"/api/applications/{application_id}/approve",
        json={
            "approved": True,
            "eeo_legal": "skipped",
            "preview_token": preview.json()["preview_token"],
        },
    )
    assert approved.status_code == 200, approved.text
    prepared["authorization_id"] = approved.json()["authorization_id"]
    return prepared


def _submitted(
    harness: Harness,
    key: str,
    *,
    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT,
) -> str:
    """A filled application that has really been submitted, and its key."""
    prepared = harness.prepare(mode=mode, idempotency_key=f"{key}-prepare")
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)
    response = harness.submit(application_id, key=f"{key}-submit")
    assert response.status_code == 200, response.text
    assert response.json()["submitted"] is True
    return application_id


def test_an_approval_does_not_authorise_a_submit_that_carries_none(
    harness: Harness,
) -> None:
    prepared = _approved_but_not_carried(harness, "gate-approved")

    response = harness.submit(
        prepared["application_id"], key="gate-approved-key", body={}
    )

    assert response.status_code == 409
    assert "preview" in response.json()["detail"]
    assert harness.adapter.filled  # the form was filled; nothing was sent
    fetched = harness.client.get(f"/api/applications/{prepared['application_id']}")
    assert fetched.json()["status"] != "SUBMITTED"


def test_a_submit_that_carries_its_own_approval_is_accepted(harness: Harness) -> None:
    prepared = _approved_but_not_carried(harness, "gate-carried")

    response = harness.submit(
        prepared["application_id"],
        key="gate-carried-key",
        body={
            "approval": {"approved": True, "eeo_legal": "skipped"},
            "authorization_id": prepared["authorization_id"],
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["submitted"] is True
    assert body["status"] == "SUBMITTED"


def test_a_submit_that_carries_a_refusal_is_refused(harness: Harness) -> None:
    prepared = _approved_but_not_carried(harness, "gate-refused")

    response = harness.submit(
        prepared["application_id"],
        key="gate-refused-key",
        body={"approval": {"approved": False}},
    )

    assert response.status_code == 409


def test_fill_only_can_never_submit(harness: Harness) -> None:
    prepared = harness.prepare(
        mode=OperationMode.FILL_ONLY, idempotency_key="gate-mode"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    response = harness.submit(application_id, key="gate-mode-key")

    assert response.status_code == 422
    assert "REVIEW_AND_SUBMIT" in response.json()["detail"]


def test_prepare_only_can_never_submit(harness: Harness) -> None:
    """The bottom rung of the mode ladder, refused by name and before a click.

    A prepare-only run opens no browser at all, so the mode gate is not
    the only thing standing in the way - but it is the one that names
    itself, and it refuses before the absence of a form would have to be
    explained. The vendor is never contacted, and nothing is registered
    for a form that was never filled.
    """
    prepared = harness.prepare(
        mode=OperationMode.PREPARE_ONLY, idempotency_key="gate-prepare"
    )
    assert prepared["opened_browser"] is False

    response = harness.submit(prepared["application_id"], key="gate-prepare-key")

    assert response.status_code == 422
    assert "REVIEW_AND_SUBMIT" in response.json()["detail"]
    assert harness.adapter.submit_calls == 0
    assert harness.registry.get(ApplicationId(prepared["application_id"])) is None


# ---------------------------------------------------------------------------
# Submit safety: one click, whichever of the three ways it is asked twice
# ---------------------------------------------------------------------------
#
# Three ways a submit reaches an employer twice, and one gate for each:
# the middleware answers the request it recognises, the per-application
# guard answers the one that arrives beside it, and the compare-and-set
# answers anything that got past both. What is pinned here is that a
# browser is released only after the row has decided, and that the live
# run - not the row - is asked whether it may be submitted.


def test_a_submit_without_an_idempotency_key_is_refused_by_name(
    harness: Harness,
) -> None:
    """The one operation whose key is required, not merely honoured (spec §45).

    Nothing identifies a submit without it, so nothing can answer a replay
    of one. The refusal names the header as a field, which is what the
    client already knows how to read off a 422, rather than as prose.
    """
    application_id = _submitted(harness, "key-required")

    response = harness.client.post(
        f"/api/applications/{application_id}/submit",
        json={"approval": {"approved": True}},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "idempotency_key_required"
    assert body["errors"][0]["field"] == "Idempotency-Key"


def test_a_second_submit_clicks_once_and_reports_a_duplicate(harness: Harness) -> None:
    """The replayed submit, and the vendor sees one form either way."""
    application_id = _submitted(harness, "dupe")

    second = harness.submit(application_id, key="dupe-again")

    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    # The application is with the employer once, not twice.
    assert harness.adapter.submit_calls == 1
    fetched = harness.client.get(f"/api/applications/{application_id}")
    assert fetched.json()["status"] == "SUBMITTED"


def test_a_submitted_row_is_a_duplicate_even_with_a_key_the_middleware_has_not_seen(
    harness: Harness,
) -> None:
    """A key that belongs to a different attempt is still the same application.

    The middleware only answers what its own table holds; the row is what
    knows the application was already submitted, and it says so rather
    than complaining that the browser is gone.
    """
    application_id = _submitted(harness, "late")

    response = harness.submit(application_id, key="late-fresh-key")

    assert response.status_code == 200
    assert response.json()["duplicate"] is True
    assert harness.adapter.submit_calls == 1


def test_a_browser_that_refuses_to_close_does_not_undo_a_submitted_row(
    harness: Harness,
) -> None:
    """The commit decides first: a shutdown failure is not a submission failure.

    `BrowserManager.close()` raises rather than swallowing when it cannot
    shut a browser down cleanly, and that signal is left alone at its
    source. Suppressed and logged here instead, so the answer to the
    candidate is the submission's own - and the row keeps what the
    employer already holds.
    """
    harness.close_refuses = True
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="close-raises"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    response = harness.submit(application_id, key="close-raises-key")

    # A 503 would say the submission failed. It did not.
    assert response.status_code == 200, response.text
    assert response.json()["submitted"] is True
    fetched = harness.client.get(f"/api/applications/{application_id}")
    assert fetched.json()["status"] == "SUBMITTED"
    assert harness.registry.get(ApplicationId(application_id)) is None


def test_the_run_is_released_when_the_submission_is_uncertain(harness: Harness) -> None:
    """An unconfirmed submission is the end of the run, not a leak.

    Nothing came back from the vendor, so the application is at rest and
    the browser it was driven through is closed with the rest - a
    Chromium the registry still holds is a Chromium nothing else will
    ever close.
    """
    harness.adapter._confirms = False
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="uncertain-close"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    response = harness.submit(application_id, key="uncertain-close-key")

    assert response.status_code == 200, response.text
    assert response.json()["submitted"] is False
    assert harness.registry.get(ApplicationId(application_id)) is None
    assert harness.opened[0].closed is True


def test_a_browser_that_refuses_to_close_on_an_uncertain_submit_is_still_released(
    harness: Harness,
) -> None:
    """The same commitment on the uncertain path, where nothing came back.

    An unconfirmed submission is the end of the run either way, and the
    teardown happens in a `finally`: what the shutdown does after the row
    has decided cannot un-decide it.
    """
    harness.close_refuses = True
    harness.adapter._confirms = False
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="uncertain-raises"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    response = harness.submit(application_id, key="uncertain-raises-key")

    assert response.status_code == 200, response.text
    assert response.json()["submitted"] is False
    assert harness.registry.get(ApplicationId(application_id)) is None
    assert harness.opened[0].closed is True


def test_a_run_the_candidate_paused_is_asked_before_it_is_clicked(
    harness: Harness,
) -> None:
    """The live run is asked, not the row (spec §31).

    A paused run is waiting on the candidate, so a submit through it is a
    question rather than a refusal: the browser stays open, because the
    form they have to answer is in it.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="paused-submit"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)
    paused = harness.client.post(f"/api/applications/{application_id}/pause")
    assert paused.status_code == 200, paused.text

    response = harness.submit(application_id, key="paused-submit-key")

    assert response.status_code == 409
    assert response.json()["code"] == "needs_user_action"
    # The run is still held, so the candidate can answer and resume.
    assert harness.registry.get(ApplicationId(application_id)) is not None
    assert harness.adapter.submit_calls == 0
    fetched = harness.client.get(f"/api/applications/{application_id}")
    assert fetched.json()["status"] == "READY_FOR_REVIEW"


def test_a_vendor_side_failure_is_recorded_on_the_row_and_releases_the_run(
    harness: Harness,
) -> None:
    """A page with no submit control is a failure the row has to carry (spec §44).

    The commit is what makes the recorded failure real: without one the
    transaction is rolled back on the way out and the application stays
    reviewable for something that never reached the vendor.
    """
    harness.adapter._submits = False
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="failure-row"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    response = harness.submit(application_id, key="failure-row-key")

    assert response.status_code == 422
    fetched = harness.client.get(f"/api/applications/{application_id}")
    assert fetched.json()["status"] == "FAILED"
    assert harness.registry.get(ApplicationId(application_id)) is None
    assert harness.opened[0].closed is True


def test_two_submits_that_arrive_together_click_the_vendor_once(
    harness: Harness,
) -> None:
    """Two submits, two keys, one form at the employer.

    The middleware answers a request that carries the *same* key, and the
    row answers one that arrives after the first is finished. This is the
    case neither can see: a second key sent from a second tab while the
    first submit is still clicking. What stops it is the per-application
    guard - the second request waits for it, re-reads the row the first
    one committed, and reports `duplicate` without touching the vendor's
    control.

    The keys are different on purpose. One key for both would be the
    replay, and the middleware would answer it before the router ever
    ran; the guard is what is under test here. Either request may finish
    first, so the two answers are ordered by their `duplicate` rather
    than by which thread produced which.
    """
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="concurrent"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(harness.submit, application_id, key="concurrent-one")
        second = pool.submit(harness.submit, application_id, key="concurrent-two")
        responses = [first.result(), second.result()]

    assert [response.status_code for response in responses] == [200, 200], [
        response.text for response in responses
    ]
    answered = sorted(
        (response.json() for response in responses), key=lambda body: body["duplicate"]
    )
    assert answered[0]["submitted"] is True
    assert answered[0]["duplicate"] is False
    assert answered[1]["submitted"] is True
    assert answered[1]["duplicate"] is True
    assert harness.adapter.submit_calls == 1, "the vendor received one form"
    fetched = harness.client.get(f"/api/applications/{application_id}")
    assert fetched.json()["status"] == "SUBMITTED"
    assert harness.registry.get(ApplicationId(application_id)) is None


# ---------------------------------------------------------------------------
# Candidate scoping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("get", ""),
        ("post", "/start"),
        ("post", "/pause"),
        ("get", "/screenshot"),
        ("get", "/answers"),
    ],
)
def test_a_foreign_application_never_resolves(
    harness: Harness, method: str, suffix: str
) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="scope")
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = getattr(harness.client, method)(
        f"/api/applications/{prepared['application_id']}{suffix}"
    )

    assert response.status_code == 404
    assert response.json()["code"] == "application_not_found"


# ---------------------------------------------------------------------------
# Skip, fail and retry
# ---------------------------------------------------------------------------
#
# Three status changes the candidate asks for from the review screen. What is
# pinned here is that the state machine decides what is legal, that a refusal
# names the status the application is actually in, that the approval gate
# survives all three, and that a retry keeps the attempt count and the answers.


def _transition(
    harness: Harness, application_id: str, action: str, **body: Any
) -> httpx.Response:
    return harness.client.post(
        f"/api/applications/{application_id}/{action}", json=body
    )


class _RecordingBus(InProcessEventBus):
    """The process bus, whose `published` list already keeps what it published."""

    def names(self) -> list[str]:
        return [event.name for event in self.published]


def _recording_bus(app: FastAPI) -> _RecordingBus:
    """Swap the app's bus for one that keeps what it publishes.

    The application is seeded before a test calls this, so everything recorded is
    the transition's own event.
    """
    bus = _RecordingBus()
    app.state.event_bus = bus
    return bus


def _walk_to(
    settings: Settings, application_id: str, target: ApplicationStatus
) -> None:
    """Drive a real application to `target` along the table's own edges.

    Nothing here writes a status directly: every step goes through
    `ApplicationStateMachineAdapter`, so the position a transition test asserts
    from is one the machine would have produced itself - and a status the table
    cannot reach is a failure here rather than a silent lie in the fixture.

    It runs in its own engine and its own loop, as `_seed_job` does, because the
    app's pool belongs to the loop `TestClient` owns.
    """

    async def _run() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                applications_repo = uow.repositories.applications
                machine = ApplicationStateMachineAdapter(applications_repo)
                record = await applications_repo.get_by_id(application_id)
                assert record is not None
                for event in _path_to(record.status, target):
                    await machine.transition(record.id, Event(event.value))
                await uow.commit()
                walked = await applications_repo.get_by_id(application_id)
                assert walked is not None
                assert walked.status is target, (
                    f"the walk stopped at {walked.status.value}, not {target.value}"
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _path_to(
    current: ApplicationStatus, target: ApplicationStatus
) -> list[ApplicationEvent]:
    """The shortest list of events that gets from one status to another.

    Breadth-first over `TRANSITIONS`, iterating the table's own insertion order,
    so the walk a test takes is the same one every run.
    """
    if current is target:
        return []
    queue: list[tuple[ApplicationStatus, list[ApplicationEvent]]] = [(current, [])]
    seen = {current}
    while queue:
        status, events = queue.pop(0)
        for event, following in TRANSITIONS[status].items():
            if following in seen:
                continue
            walked = [*events, event]
            if following is target:
                return walked
            seen.add(following)
            queue.append((following, walked))
    raise AssertionError(
        f"no path from {current.value} to {target.value} in the transition table"
    )


def _at(
    harness: Harness,
    status: str,
    *,
    mode: OperationMode = OperationMode.REVIEW_AND_SUBMIT,
    key: str | None = None,
) -> str:
    """A real application, prepared and walked to `status`.

    A real row and a real run: the browser the run opened is the one the
    skip/fail lifecycle assertions look at, and the answers the candidate typed
    are the ones a retry must not lose.
    """
    prepared = harness.prepare(
        mode=mode,
        idempotency_key=key or f"seed-{status.lower()}-{uuid.uuid4().hex[:8]}",
    )
    application_id = str(prepared["application_id"])
    stored = harness.client.put(
        f"/api/applications/{application_id}/answers",
        json={"answers": CANDIDATE_ANSWERS},
    )
    assert stored.status_code == 200, stored.text
    _walk_to(harness.settings, application_id, ApplicationStatus(status))
    return application_id


def _discovered(harness: Harness, *, mode: OperationMode) -> str:
    """An application row at `DISCOVERED`, as the discovery automation creates it.

    `prepare` always creates at `PLANNING`, and no edge leads back to
    `DISCOVERED`, so the one status a candidate can skip before planning anything
    is seeded as the row it is: a `DISCOVERED` application with its own
    idempotency key and submission token.
    """

    async def _run() -> str:
        engine = build_engine(harness.settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                now = datetime(2026, 1, 1, tzinfo=UTC)
                record = ApplicationRecord(
                    id=ApplicationId(str(uuid.uuid4())),
                    candidate_id=harness.candidate,
                    job_id=harness.job.id,
                    status=ApplicationStatus.DISCOVERED,
                    mode=mode,
                    idempotency_key=f"discovered-{uuid.uuid4().hex[:8]}",
                    attempt=1,
                    submission_token=f"tok-{uuid.uuid4().hex}",
                    created_at=now,
                    updated_at=now,
                )
                created = await uow.repositories.applications.create(record)
                await uow.commit()
                return str(created.id)
        finally:
            await engine.dispose()

    return asyncio.run(_run())


class TestSkip:
    """`SKIP` is the candidate declining an application; nothing is sent."""

    def test_skipping_from_the_review_page_skips_it(self, harness: Harness) -> None:
        application_id = _at(harness, "READY_FOR_REVIEW")

        response = _transition(harness, application_id, "skip")

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "SKIPPED"
        assert body["previous_status"] == "READY_FOR_REVIEW"
        assert body["event"] == "skip"
        assert body["changed"] is True
        assert body["application_id"] == application_id

    def test_skipping_an_application_never_planned_opens_no_browser(
        self, harness: Harness
    ) -> None:
        """A candidate who never planned it can still decline it."""
        application_id = _discovered(harness, mode=OperationMode.PREPARE_ONLY)

        response = _transition(harness, application_id, "skip")

        assert response.status_code == 200
        assert response.json()["status"] == "SKIPPED"
        assert harness.opened == []

    @pytest.mark.parametrize(
        "status",
        [
            "PLANNING",
            "GENERATING_ANSWERS",
            "GATHERING_CONTEXT",
            "VALIDATING",
            "PREPARING",
            "READY_FOR_REVIEW",
        ],
    )
    def test_every_status_before_review_is_skippable(
        self, harness: Harness, status: str
    ) -> None:
        application_id = _at(harness, status)

        assert _transition(harness, application_id, "skip").status_code == 200

    @pytest.mark.parametrize(
        "status",
        ["SUBMITTING", "SUBMITTED", "REJECTED", "DUPLICATE", "EXPIRED"],
    )
    def test_a_status_with_no_skip_edge_is_refused_with_its_own_name(
        self, harness: Harness, status: str
    ) -> None:
        application_id = _at(harness, status)

        response = _transition(harness, application_id, "skip")

        assert response.status_code == 422
        assert status in response.json()["detail"], (
            "the refusal does not name the status the application is actually in"
        )
        assert _summary(harness, application_id)["status"] == status

    def test_skipping_twice_is_answered_rather_than_refused(
        self, harness: Harness
    ) -> None:
        application_id = _at(harness, "READY_FOR_REVIEW")

        first = _transition(harness, application_id, "skip")
        second = _transition(harness, application_id, "skip")

        assert first.json()["changed"] is True
        assert second.status_code == 200
        assert second.json()["changed"] is False
        assert second.json()["status"] == "SKIPPED"
        assert second.json()["previous_status"] == "SKIPPED"
        assert second.json()["attempt"] == first.json()["attempt"]


class TestFail:
    """`FAILED` with the candidate's reason, and the mode gate in front of it."""

    def test_failing_records_the_status_and_the_reason(self, harness: Harness) -> None:
        application_id = _at(harness, "READY_FOR_REVIEW")
        bus = _recording_bus(harness.app)

        response = _transition(
            harness, application_id, "fail", reason="the site rejected the upload"
        )

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "FAILED"
        assert body["previous_status"] == "READY_FOR_REVIEW"
        assert body["event"] == "fail"
        assert body["reason"] == "the site rejected the upload"
        # The reason is recorded on the audit trail and only there: the row's
        # `blocked_reason` describes a *blocked* application, and a failure filed
        # there would be read back as a policy block.
        assert len(bus.published) == 1
        event = bus.published[0]
        assert event.name == "application.status_changed"
        assert event.payload["reason"] == "the site rejected the upload"
        assert event.payload["previous"] == "READY_FOR_REVIEW"
        assert event.payload["current"] == "FAILED"
        assert event.candidate_id == harness.candidate
        assert str(event.application_id) == application_id
        row = _row(harness, application_id)
        assert row["status"] == "FAILED"
        assert row["blocked_reason"] is None

    @pytest.mark.parametrize("status", ["GENERATING_ANSWERS", "READY_FOR_REVIEW"])
    def test_failing_is_legal_from_the_two_statuses_that_can_fail(
        self, harness: Harness, status: str
    ) -> None:
        application_id = _at(harness, status)

        assert (
            _transition(harness, application_id, "fail", reason="it failed").status_code
            == 200
        )

    @pytest.mark.parametrize(
        "status",
        ["SUBMITTED", "REJECTED", "DUPLICATE", "EXPIRED", "SKIPPED", "USER_DECLINED"],
    )
    def test_a_status_with_no_fail_edge_is_refused_with_its_own_name(
        self, harness: Harness, status: str
    ) -> None:
        application_id = _at(harness, status)

        response = _transition(harness, application_id, "fail", reason="too late")

        assert response.status_code == 422
        assert status in response.json()["detail"]
        assert _summary(harness, application_id)["status"] == status, (
            "a refused fail wrote a status anyway"
        )

    @pytest.mark.parametrize(
        "mode",
        [OperationMode.PREPARE_ONLY, OperationMode.FILL_ONLY],
    )
    def test_only_review_and_submit_may_fail(
        self, harness: Harness, mode: OperationMode
    ) -> None:
        """A mode that can never submit cannot claim a submission failed.

        `SEARCH_ONLY` is absent because it creates no application to fail, which
        is the same rule one rung further up the ladder.
        """
        application_id = _at(
            harness, "READY_FOR_REVIEW", mode=mode, key=f"fail-mode-{mode.value}"
        )

        response = _transition(harness, application_id, "fail", reason="nope")

        assert response.status_code == 422
        assert "REVIEW_AND_SUBMIT" in response.json()["detail"]
        assert _summary(harness, application_id)["status"] == "READY_FOR_REVIEW"

    def test_failing_twice_answers_again_and_writes_once(
        self, harness: Harness
    ) -> None:
        application_id = _at(harness, "READY_FOR_REVIEW")
        bus = _recording_bus(harness.app)

        first = _transition(harness, application_id, "fail", reason="first")
        second = _transition(harness, application_id, "fail", reason="second")

        assert first.json()["changed"] is True
        assert second.status_code == 200
        assert second.json()["changed"] is False
        assert second.json()["status"] == "FAILED"
        assert second.json()["attempt"] == first.json()["attempt"]
        # The second call is answered from the row it read, not by a second
        # write: the first reason stands, and nothing was published twice.
        assert len(bus.published) == 1
        assert bus.published[0].payload["reason"] == "first"


class TestRetry:
    """`RETRY` returns an application to a status a run can continue from."""

    @pytest.mark.parametrize("failed_from", ["READY_FOR_REVIEW", "GENERATING_ANSWERS"])
    def test_retry_returns_a_failed_application_to_discovered(
        self, harness: Harness, failed_from: str
    ) -> None:
        application_id = _at(harness, failed_from)
        _transition(harness, application_id, "fail", reason="site rejected it")

        response = _transition(harness, application_id, "retry", reason="trying again")

        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "DISCOVERED"
        assert body["previous_status"] == "FAILED"
        assert body["event"] == "retry"
        assert body["reason"] == "trying again"

    @pytest.mark.parametrize("paused_in", ["SKIPPED", "BLOCKED", "USER_DECLINED"])
    def test_retry_reopens_the_statuses_a_candidate_stopped(
        self, harness: Harness, paused_in: str
    ) -> None:
        application_id = _at(harness, paused_in)

        response = _transition(harness, application_id, "retry", reason="second look")

        assert response.status_code == 200
        assert response.json()["status"] == "DISCOVERED"

    def test_a_retry_keeps_the_attempt_count_and_the_answers(
        self, harness: Harness
    ) -> None:
        """A retry must not cost the candidate what they already typed."""
        application_id = _at(harness, "READY_FOR_REVIEW")
        attempt_before = _row(harness, application_id)["attempt"]
        assert attempt_before > 0

        _transition(harness, application_id, "fail", reason="site rejected it")
        response = _transition(harness, application_id, "retry", reason="retry")

        assert response.json()["attempt"] == attempt_before
        assert _row(harness, application_id)["attempt"] == attempt_before, (
            "the retry reset the attempt count"
        )
        answers = harness.client.get(f"/api/applications/{application_id}/answers")
        assert answers.status_code == 200
        stored = {
            answer["field_id"]: answer["value"] for answer in answers.json()["answers"]
        }
        assert stored == CANDIDATE_ANSWERS, "the retry wiped the candidate's answers"

    def test_retry_from_a_crashed_submit_returns_it_to_review(
        self, harness: Harness
    ) -> None:
        """A retry may not re-enter `SUBMITTING`: review comes first, always."""
        application_id = _at(harness, "SUBMITTING")

        response = _transition(harness, application_id, "retry")

        assert response.status_code == 200
        assert response.json()["status"] == "READY_FOR_REVIEW"

    @pytest.mark.parametrize(
        "status",
        [
            "SUBMITTED",
            "REJECTED",
            "DUPLICATE",
            "EXPIRED",
            "PLANNING",
            "GATHERING_CONTEXT",
            "GENERATING_ANSWERS",
            "VALIDATING",
            "PREPARING",
        ],
    )
    def test_a_status_with_no_retry_edge_is_refused_with_its_own_name(
        self, harness: Harness, status: str
    ) -> None:
        application_id = _at(harness, status)

        response = _transition(harness, application_id, "retry")

        assert response.status_code == 422
        assert status in response.json()["detail"]
        assert _summary(harness, application_id)["status"] == status, (
            "a refused retry wrote a status anyway"
        )

    @pytest.mark.parametrize(
        "mode",
        [OperationMode.PREPARE_ONLY, OperationMode.FILL_ONLY],
    )
    def test_only_review_and_submit_may_retry(
        self, harness: Harness, mode: OperationMode
    ) -> None:
        application_id = _at(
            harness, "READY_FOR_REVIEW", mode=mode, key=f"retry-mode-{mode.value}"
        )

        response = _transition(harness, application_id, "retry")

        assert response.status_code == 422
        assert "REVIEW_AND_SUBMIT" in response.json()["detail"]

    def test_retrying_an_application_already_at_a_retry_target_answers_again(
        self, harness: Harness
    ) -> None:
        """`DISCOVERED` and `READY_FOR_REVIEW` are what a retry produces.

        A repeat, or a retry aimed at an application that never left those
        statuses, is answered with the status that is actually there rather than
        refused - the effect the caller asked for is already in place.
        """
        application_id = _at(harness, "READY_FOR_REVIEW")

        response = _transition(harness, application_id, "retry")

        assert response.status_code == 200
        assert response.json()["status"] == "READY_FOR_REVIEW"
        assert response.json()["changed"] is False


class TestTheGateSurvivesEveryTransition:
    """None of the three can weaken the approval gate or lead to a submission."""

    @pytest.mark.parametrize("action", ["skip", "fail", "retry"])
    def test_no_transition_submits(self, harness: Harness, action: str) -> None:
        application_id = _at(harness, "READY_FOR_REVIEW")

        assert _transition(harness, application_id, action).status_code == 200

        stored = _summary(harness, application_id)
        assert stored["status"] != "SUBMITTED"
        assert stored.get("confirmation") is None

    def test_a_retried_application_is_not_submittable_without_an_approval(
        self, harness: Harness
    ) -> None:
        """The strongest form of the claim: the submit gate still refuses after a retry."""
        application_id = _at(harness, "READY_FOR_REVIEW")
        _transition(harness, application_id, "fail", reason="site rejected it")
        _transition(harness, application_id, "retry", reason="retry")

        response = harness.client.post(
            f"/api/applications/{application_id}/submit",
            json={"idempotency_key": "submit-after-retry", "eeo_legal": "no"},
        )

        assert response.status_code == 422
        assert _summary(harness, application_id)["status"] == "DISCOVERED"

    def test_skipping_and_failing_release_the_browser_a_retry_does_not(
        self, harness: Harness
    ) -> None:
        """A finished run's browser is closed; a retried run's must survive."""
        opened: dict[str, Any] = {}
        for _ in range(3):
            before = len(harness.opened)
            application_id = _at(harness, "READY_FOR_REVIEW")
            opened[application_id] = harness.opened[before]
        registry = harness.registry
        assert len(harness.opened) == 3

        skipped, failed, retried = list(opened)
        _transition(harness, skipped, "skip")
        _transition(harness, failed, "fail")
        _transition(harness, retried, "retry")

        assert opened[skipped].closed is True, "a skipped run kept its browser"
        assert opened[failed].closed is True, "a failed run kept its browser"
        assert opened[retried].closed is False, "a retry closed the run it continues"
        assert registry.get(ApplicationId(skipped)) is None
        assert registry.get(ApplicationId(failed)) is None
        assert registry.get(ApplicationId(retried)) is not None, (
            "a retry dropped the run it continues"
        )


class TestRecoveringAnUncertainSubmission:
    """The two edges out of `SUBMISSION_UNCERTAIN` (spec §29, §53).

    The engine refuses to guess when the vendor's confirmation never
    arrives - which is correct - and then stranded the candidate in a status
    nothing could move out of. What is pinned here is the shape of the
    recovery: the candidate's own artefact confirms, never the page's
    silence; a retry is the candidate's own request and never the system's;
    and a mode that can never submit is refused by name at both edges.
    """

    def _confirm(self, harness: Harness, application_id: str, **body: Any) -> Any:
        return harness.client.post(
            f"/api/applications/{application_id}/confirm-submission", json=body
        )

    def test_the_candidates_artefact_confirms_an_uncertain_submission(
        self, harness: Harness
    ) -> None:
        application_id = _at(harness, "SUBMISSION_UNCERTAIN")
        bus = _recording_bus(harness.app)

        response = self._confirm(
            harness,
            application_id,
            artefact="Greenhouse emailed me: your application was received.",
            url="https://boards.example.test/jobs/1/confirmation",
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "SUBMITTED"
        assert body["submitted"] is True
        assert body["duplicate"] is False
        artefact = "Greenhouse emailed me: your application was received."
        assert body["confirmation"]["text"] == artefact
        assert (
            body["confirmation"]["url"]
            == "https://boards.example.test/jobs/1/confirmation"
        )
        # The artefact is durable, and it says the candidate supplied it.
        submission = _submission_view(harness, application_id)
        assert submission["confirmed"] is True
        evidence = submission["confirmation_evidence"]
        assert evidence["provenance"] == "user-provided"
        assert evidence["text"] == artefact
        # The audit trail carries the table's own edge.
        assert len(bus.published) == 1
        assert bus.published[0].payload["event"] == "submission_confirmed"
        assert bus.published[0].payload["previous"] == "SUBMISSION_UNCERTAIN"
        assert bus.published[0].payload["current"] == "SUBMITTED"
        # Nothing was ever clicked: the confirmation is the candidate's word,
        # recorded, not a form the system filled in again.
        assert harness.adapter.submit_calls == 0

    def test_a_confirmation_without_an_artefact_is_refused(
        self, harness: Harness
    ) -> None:
        """No artefact, no confirmation: the body is the whole input."""
        application_id = _at(harness, "SUBMISSION_UNCERTAIN")

        missing = self._confirm(harness, application_id)
        blank = self._confirm(harness, application_id, artefact="   ")

        assert missing.status_code == 422
        assert blank.status_code == 422
        assert _summary(harness, application_id)["status"] == "SUBMISSION_UNCERTAIN"

    @pytest.mark.parametrize("status", ["READY_FOR_REVIEW", "SUBMITTING"])
    def test_a_status_that_is_not_uncertain_cannot_be_confirmed(
        self, harness: Harness, status: str
    ) -> None:
        """Confirming is the answer to "what happened?", not to "send this"."""
        application_id = _at(harness, status)

        response = self._confirm(
            harness, application_id, artefact="the vendor emailed me"
        )

        assert response.status_code == 422
        assert status in response.json()["detail"]
        assert _summary(harness, application_id)["status"] == status
        assert harness.adapter.submit_calls == 0

    def test_an_already_confirmed_submission_answers_as_a_duplicate(
        self, harness: Harness
    ) -> None:
        application_id = _at(harness, "SUBMISSION_UNCERTAIN")
        first = self._confirm(harness, application_id, artefact="the vendor emailed me")
        assert first.status_code == 200, first.text

        second = self._confirm(
            harness, application_id, artefact="the vendor emailed me"
        )

        assert second.status_code == 200
        assert second.json()["duplicate"] is True
        assert second.json()["status"] == "SUBMITTED"
        assert _summary(harness, application_id)["status"] == "SUBMITTED"

    @pytest.mark.parametrize(
        "mode", [OperationMode.PREPARE_ONLY, OperationMode.FILL_ONLY]
    )
    def test_only_review_and_submit_may_confirm(
        self, harness: Harness, mode: OperationMode
    ) -> None:
        """Confirming is submitting: the mode gate that guards one guards both.

        An uncertain submission only exists in `REVIEW_AND_SUBMIT` in the
        first place. The gate is here so a row driven to that status by hand
        - as these fixtures do - is still refused by name rather than
        confirmed into a send the mode forbids.
        """
        application_id = _at(
            harness, "SUBMISSION_UNCERTAIN", mode=mode, key=f"confirm-mode-{mode.value}"
        )

        response = self._confirm(
            harness, application_id, artefact="the vendor emailed me"
        )

        assert response.status_code == 422
        assert "REVIEW_AND_SUBMIT" in response.json()["detail"]
        assert _summary(harness, application_id)["status"] == "SUBMISSION_UNCERTAIN"

    def test_retry_from_an_uncertain_submission_opens_a_fresh_review_cycle(
        self, harness: Harness
    ) -> None:
        """The second edge, and the reason it is not automatic.

        A retry returns the application to review - the one status the
        submit gate still guards - and it is applied only because the
        candidate asked. Nothing here submits: the vendor is not contacted,
        the attempt count stands, and a submission through the fresh cycle
        still needs an approval carried on its own request.
        """
        prepared = harness.prepare(
            mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="uncertain-cycle"
        )
        application_id = prepared["application_id"]
        harness.fill_to_review(application_id)
        _walk_to(
            harness.settings, application_id, ApplicationStatus.SUBMISSION_UNCERTAIN
        )
        attempt_before = _row(harness, application_id)["attempt"]

        response = _transition(
            harness, application_id, "retry", reason="let me look again"
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "READY_FOR_REVIEW"
        assert body["previous_status"] == "SUBMISSION_UNCERTAIN"
        assert body["attempt"] == attempt_before
        assert harness.adapter.submit_calls == 0
        submitted = harness.submit(application_id, key="cycle-then-submit", body={})

        assert submitted.status_code == 409
        assert "preview" in submitted.json()["detail"]
        assert _summary(harness, application_id)["status"] == "READY_FOR_REVIEW"

    @pytest.mark.parametrize(
        "status", ["SUBMITTING", "SUBMITTED", "SUBMISSION_UNCERTAIN"]
    )
    def test_the_next_tool_route_answers_for_a_submission_outcome(
        self, harness: Harness, status: str
    ) -> None:
        """An advisory route answers with a decision, never with a 422.

        `SUBMITTING` and `SUBMITTED` used to raise a `PermanentError` out of
        `choose_next_tool`, which turned "what should I do next?" into a
        request validation failure. The policy answers instead: wait for the
        result, and ask the candidate to resolve the uncertainty.
        """
        application_id = _at(harness, status)

        response = harness.client.get(f"/api/applications/{application_id}/next-tool")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == status
        if status == "SUBMISSION_UNCERTAIN":
            assert body["next_tool"]["name"] == "request_user_input"
            assert "confirm" in body["reason"].lower()
        else:
            assert body["next_tool"]["name"] == "wait"
            assert not body["next_tool"]["requires_browser"]


class TestTransitionsAreOutsideTheIdempotencyGuard:
    """The idempotency guard covers submit only, and these three are not that endpoint.

    A repeated `Idempotency-Key` header on a transition is therefore harmless:
    the request is answered, not replayed and not refused with 409. The key
    protects against a *duplicated submission*, which is the irreversible act; a
    status change is idempotent by construction, so guarding it would buy a
    second bookkeeping table and refuse a legitimate second click.
    """

    def test_a_repeated_idempotency_key_does_not_block_a_transition(
        self, harness: Harness
    ) -> None:
        application_id = _at(harness, "READY_FOR_REVIEW")
        headers = {"Idempotency-Key": "the-same-key"}

        first = harness.client.post(
            f"/api/applications/{application_id}/skip", json={}, headers=headers
        )
        second = harness.client.post(
            f"/api/applications/{application_id}/skip", json={}, headers=headers
        )

        assert first.status_code == 200
        assert second.status_code == 200
        assert (first.json()["changed"], second.json()["changed"]) == (True, False)

    def test_a_transition_needs_no_body_at_all(self, harness: Harness) -> None:
        """All three are one click, so none of them may demand a field."""
        application_id = _at(harness, "READY_FOR_REVIEW")

        response = harness.client.post(f"/api/applications/{application_id}/skip")

        assert response.status_code == 200
        assert response.json()["reason"] == ""

    def test_the_guard_still_names_only_the_submit_path(self) -> None:
        """The guard's decision, read from the middleware that makes it.

        `search`, `prepare` and `submit` are the three replay-guarded operations,
        because each of them can create or send something irreversible. A status
        change does none of those, so none of the three endpoints in this file
        appears in the guarded set - which is the decision, stated where it is
        made, rather than inferred from a 200.
        """
        guarded = {SEARCH_PATH, PREPARE_PATH, SUBMIT_PATTERN}

        assert SUBMIT_PATTERN.endswith("/submit$")
        assert not [
            path
            for path in guarded
            if "skip" in path or "fail" in path or "retry" in path
        ]


def _summary(harness: Harness, application_id: str) -> dict[str, Any]:
    """The application as its own GET reports it, which is where the status is."""
    response = harness.client.get(f"/api/applications/{application_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _submission_view(harness: Harness, application_id: str) -> dict[str, Any]:
    """The submission half of the §35 snapshot, where confirmation evidence lives."""
    response = harness.client.get(f"/api/applications/{application_id}/snapshot")
    assert response.status_code == 200, response.text
    return dict(response.json()["submission"])


def _row(harness: Harness, application_id: str) -> dict[str, Any]:
    """The persisted row, as the applications list reports it.

    The list response is the only one carrying `attempt` and `blocked_reason`, so
    it is where the attempt count and the untouched blocker column are read.
    """
    response = harness.client.get("/api/applications")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    return next(item for item in items if item["id"] == application_id)


@pytest.mark.parametrize("action", ["skip", "fail", "retry"])
def test_a_foreign_application_never_resolves_a_transition(
    harness: Harness, action: str
) -> None:
    application_id = _at(harness, "READY_FOR_REVIEW")
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = _transition(harness, application_id, action, reason="not yours")

    assert response.status_code == 404
    assert response.json()["code"] == "application_not_found"


def test_boolean_only_and_legacy_yolo_consent_never_authorize_a_click(harness):
    prepared = harness.prepare(
        mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key="scoped-gate"
    )
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)
    for body in [{"approved": True}, {"approved": True, "source": "assistant_yolo"}]:
        response = harness.client.post(
            f"/api/applications/{application_id}/approve", json=body
        )
        assert response.status_code in {409, 422}
    refused = harness.submit(
        application_id, key="boolean-only", body={"approval": {"approved": True}}
    )
    assert refused.status_code == 409
    assert harness.adapter.submit_calls == 0


def test_live_value_edit_invalidates_the_preview_and_issued_grant(harness):
    prepared = _approved_but_not_carried(harness, "stale-final-values")
    application_id = prepared["application_id"]
    harness.registry.get(ApplicationId(application_id)).run.driver.page.values[
        "full_name"
    ] = "Edited"
    refused = harness.submit(
        application_id,
        key="stale-grant",
        body={
            "approval": {"approved": True},
            "authorization_id": prepared["authorization_id"],
        },
    )
    assert refused.status_code == 409
    assert harness.adapter.submit_calls == 0


def _disconnect_browser(harness: Harness) -> None:
    from app.interfaces.api.routers import connections

    harness.app.dependency_overrides[connections.get_uow] = (
        harness.app.dependency_overrides[applications.get_uow]
    )
    response = harness.client.post("/api/connections/browser/disconnect")
    assert response.status_code == 200, response.text


def test_browser_revocation_blocks_new_launch(harness: Harness) -> None:
    _disconnect_browser(harness)
    response = harness.client.post(
        "/api/applications/prepare",
        json={
            "job_id": str(harness.job.id),
            "url": APPLY_URL,
            "mode": OperationMode.FILL_ONLY.value,
            "idempotency_key": "browser-disabled",
        },
    )
    assert response.status_code == 403, response.text
    assert response.json()["rule"] == "USER_DISABLED"
    assert harness.opened == []
    assert harness.adapter.filled == []


def test_browser_revocation_after_approval_blocks_submit_click(
    harness: Harness,
) -> None:
    prepared = _approved_but_not_carried(harness, "revoked-after-approval")
    _disconnect_browser(harness)
    response = harness.submit(
        prepared["application_id"],
        key="revoked-click",
        body={
            "approval": {"approved": True, "eeo_legal": "skipped"},
            "authorization_id": prepared["authorization_id"],
        },
    )
    assert response.status_code == 403, response.text
    assert response.json()["rule"] == "USER_DISABLED"
    assert harness.adapter.submit_calls == 0
    row = harness.client.get(f"/api/applications/{prepared['application_id']}").json()
    assert row["status"] != "SUBMITTED"


def test_completed_submission_remains_auditable_after_browser_revocation(
    harness: Harness,
) -> None:
    application_id = _submitted(harness, "completed-before-revocation")
    _disconnect_browser(harness)
    replayed = harness.submit(application_id, key="completed-after-revocation")
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["duplicate"] is True
    assert replayed.json()["submitted"] is True
    assert harness.adapter.submit_calls == 1
