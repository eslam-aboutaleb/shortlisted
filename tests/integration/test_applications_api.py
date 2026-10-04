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
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.application.interrupts import HmacTokenSigner, PauseKind
from app.config.settings import Settings
from app.domain.common.clock import FrozenClock
from app.domain.common.ids import ApplicationId, CandidateId, JobId, ResumeId, SessionId
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationStep,
    FieldKind,
    InterruptReason,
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


def _count_applications(settings: Settings, candidate: CandidateId) -> int:
    """How many application rows the candidate owns."""

    async def _run() -> int:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                page = await uow.repositories.applications.list_by_status(candidate_id=candidate)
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
    ) -> None:
        self._session_id = session_id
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

    def __init__(self, form: ApplicationForm) -> None:
        self._form = form
        self.filled: list[tuple[str, str]] = []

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

    async def navigate_next(self, page: Any) -> bool:
        return False

    async def submit(self, page: Any) -> bool:
        return True

    async def confirmation_text(self, page: Any) -> str:
        return "We received your application."

    async def detect_submission(self, page: Any) -> bool:
        return True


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

    @property
    def registry(self) -> Any:
        return self.app.state.run_registry

    @property
    def opened(self) -> list[_RecordingSession]:
        return self.sessions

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
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="prepare-holds-run")

    assert prepared["opened_browser"] is True
    assert len(harness.opened) == 1
    entry = harness.registry.get(ApplicationId(prepared["application_id"]))
    assert entry is not None
    assert entry.run.session is harness.opened[0]
    assert harness.opened[0].closed is False


def test_prepare_only_never_opens_a_browser(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.PREPARE_ONLY, idempotency_key="prepare-only")

    assert prepared["opened_browser"] is False
    assert harness.opened == []
    assert harness.registry.get(ApplicationId(prepared["application_id"])) is None


def test_start_continues_the_browser_prepare_opened(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="prepare-then-start")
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
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-no-bare-id")
    harness.fill_to_review(prepared["application_id"])

    response = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot")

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

    body = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot").json()

    expires_at = datetime.fromisoformat(body["expires_at"])
    assert before < expires_at <= before + applications.SCREENSHOT_TTL + timedelta(seconds=2)


def test_the_screenshot_url_streams_the_bytes_before_it_expires(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-works")
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot").json()

    response = harness.client.get(body["screenshot"])

    assert response.status_code == 200
    assert response.content == harness.png
    assert response.headers["content-type"].startswith("image/png")
    assert response.headers["cache-control"] == "no-store"


def test_the_screenshot_url_is_refused_once_it_expired(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-expired")
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot").json()
    expires_at = datetime.fromisoformat(body["expires_at"])
    harness.app.dependency_overrides[applications.get_clock] = lambda: _after(
        expires_at + timedelta(seconds=1)
    )

    response = harness.client.get(body["screenshot"])

    assert response.status_code == 422


def test_the_screenshot_url_is_refused_for_another_candidate(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-foreign")
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot").json()
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = harness.client.get(body["screenshot"])

    assert response.status_code == 422


def test_a_tampered_screenshot_token_is_refused(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-tampered")
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot").json()
    forged = body["screenshot"][:-1] + ("a" if not body["screenshot"].endswith("a") else "b")

    response = harness.client.get(forged)

    assert response.status_code == 422


def test_the_screenshot_token_is_signed_with_the_process_master_key(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="signer")
    harness.fill_to_review(prepared["application_id"])
    body = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot").json()
    encoded, _, signature = body["screenshot"].rsplit("/", 1)[1].partition(".")
    token = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))

    # A different key must not validate it: that is what makes the URL a
    # capability this process issued rather than a guessable reference. The
    # key is the process master key, the same one resume tokens use.
    assert HmacTokenSigner(b"a-different-key").verify(token, signature) is False
    assert HmacTokenSigner(harness.settings.security.master_key.encode()).verify(token, signature)


def test_a_screenshot_is_still_candidate_scoped(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="shot-scoped")
    harness.fill_to_review(prepared["application_id"])
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = harness.client.get(f"/api/applications/{prepared['application_id']}/screenshot")

    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Pause and resume (spec §31)
# ---------------------------------------------------------------------------


def test_pause_answers_in_the_ports_own_vocabulary(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="pause-vocabulary")

    response = harness.client.post(f"/api/applications/{prepared['application_id']}/pause")

    assert response.status_code == 200
    body = response.json()
    assert body["kind"] in {kind.value for kind in PauseKind}
    assert body["reason"] in {reason.value for reason in InterruptReason}
    assert body["resume_token"].startswith("rt_")


def test_pause_surfaces_the_browser_and_names_the_position(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="pause-headed")

    body = harness.client.post(f"/api/applications/{prepared['application_id']}/pause").json()

    assert harness.opened[0].promoted == 1
    assert body["url"] == APPLY_URL
    assert body["step_index"] == 0


def test_resume_refuses_a_token_that_is_not_the_pauses(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="resume-wrong-token")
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
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="resume-right-token")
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
    prepared = harness.prepare(mode=OperationMode.PREPARE_ONLY, idempotency_key="pause-no-run")

    response = harness.client.post(f"/api/applications/{prepared['application_id']}/pause")

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# The human gate (spec §30, §53)
# ---------------------------------------------------------------------------


def _approved_but_not_carried(harness: Harness, key: str) -> dict[str, Any]:
    prepared = harness.prepare(mode=OperationMode.REVIEW_AND_SUBMIT, idempotency_key=key)
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)
    approved = harness.client.post(
        f"/api/applications/{application_id}/approve",
        json={"approved": True, "eeo_legal": "skipped"},
    )
    assert approved.status_code == 200, approved.text
    return prepared


def test_an_approval_does_not_authorise_a_submit_that_carries_none(harness: Harness) -> None:
    prepared = _approved_but_not_carried(harness, "gate-approved")

    response = harness.client.post(
        f"/api/applications/{prepared['application_id']}/submit", json={}
    )

    assert response.status_code == 409
    assert "approval" in response.json()["detail"]
    assert harness.adapter.filled  # the form was filled; nothing was sent
    fetched = harness.client.get(f"/api/applications/{prepared['application_id']}")
    assert fetched.json()["status"] != "SUBMITTED"


def test_a_submit_that_carries_its_own_approval_is_accepted(harness: Harness) -> None:
    prepared = _approved_but_not_carried(harness, "gate-carried")

    response = harness.client.post(
        f"/api/applications/{prepared['application_id']}/submit",
        json={"approval": {"approved": True, "eeo_legal": "skipped"}},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["submitted"] is True
    assert body["status"] == "SUBMITTED"


def test_a_submit_that_carries_a_refusal_is_refused(harness: Harness) -> None:
    prepared = _approved_but_not_carried(harness, "gate-refused")

    response = harness.client.post(
        f"/api/applications/{prepared['application_id']}/submit",
        json={"approval": {"approved": False}},
    )

    assert response.status_code == 409


def test_fill_only_can_never_submit(harness: Harness) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="gate-mode")
    application_id = prepared["application_id"]
    harness.fill_to_review(application_id)

    response = harness.client.post(
        f"/api/applications/{application_id}/submit",
        json={"approval": {"approved": True}},
    )

    assert response.status_code == 422
    assert "REVIEW_AND_SUBMIT" in response.json()["detail"]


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
def test_a_foreign_application_never_resolves(harness: Harness, method: str, suffix: str) -> None:
    prepared = harness.prepare(mode=OperationMode.FILL_ONLY, idempotency_key="scope")
    harness.act_as(CandidateId(f"app-api-{uuid.uuid4().hex[:12]}"))

    response = getattr(harness.client, method)(
        f"/api/applications/{prepared['application_id']}{suffix}"
    )

    assert response.status_code == 404
    assert response.json()["code"] == "application_not_found"
