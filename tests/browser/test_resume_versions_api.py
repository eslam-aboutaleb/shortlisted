"""API tests for the resumes endpoint (§2.4.2, §2.4.5).

These run against the real application factory with the
real use cases, the real encrypted local storage and -
for the render endpoint - the real Playwright renderer
and ATS validator; only the UnitOfWork is swapped for
the in-memory one. The behaviours pinned here are the
ones the selection screen and the render button depend
on: listing shows uploads and derivations alike, a
variant is a one-level derivation of an original, and
rendering a tailored version produces a real, ATS-safe
PDF that is stored encrypted.

These live in `tests/browser/` under the `browser` marker, not
`tests/integration/`, because the only heavyweight they need is Chromium:
every UnitOfWork here is the in-memory one, so the suite opens no database,
even though the `settings` fixture names a Postgres DSN that `create_app`
never connects to at startup. Of these, the two render tests (POST `/pdf`
after a tailoring) are what actually launch Chromium; the `/pdf` refusal
tests and the list/variant tests exercise the same real app factory and the
same real-playwright renderer wiring without launching a browser - the mix
`test_tailored_rendering.py` already carries in this suite. The `browser`
marker puts them in front of `make test-browser` and the `browser` stage of
`Dockerfile.test` (which install Chromium) and keeps them out of the offline
gate. Left `integration, api`-marked, those two render tests are among the
three `chrome-headless-shell` failures that forced the offline gate to
deselect the whole `integration` marker (see `Dockerfile.test`); relocating
the module is the fix, and no assertion below is changed.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import TracebackType
from typing import Self

import pytest
from fastapi.testclient import TestClient

from app.application.resume.tailoring import tailor_resume
from app.config.settings import Settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.resume import (
    EmphasizeProject,
    ReorderBullets,
    TailoringRequest,
    bullet_ids,
    extract_blocks,
)
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.crypto.document_parser import (
    CompositeDocumentParser,
    PdfDocumentParser,
)
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.resume.ats_validation import validate_ats_artifact
from app.infrastructure.resume.rendering import PlaywrightResumeRenderer
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import resumes

pytestmark = pytest.mark.browser

#: A fixed 32-byte key: encryption tests must be hermetic and
#: reproducible, and the real master key never reaches a test.
TEST_MASTER_KEY = "0123456789abcdef0123456789abcdef"

CV_TEXT = """\
Jane Candidate
Senior Backend Engineer

SUMMARY
-------
Backend engineer with 8 years of experience building distributed
systems in Python and Go. Led a team of four through two major
migrations and cares about observable, testable code.

EXPERIENCE
----------
Senior Backend Engineer, Acme Systems (2021 - present)
- Designed the job-matching service that serves 2M requests a day
- Cut p99 latency from 900ms to 120ms by moving hot paths to Go
- Mentored three engineers to promotion

Backend Engineer, Widgets Inc (2017 - 2021)
- Built the billing pipeline on Python and PostgreSQL
- Introduced structured logging and reduced incident MTTR by half

SKILLS
------
Python, Go, PostgreSQL, Redis, Docker, Kubernetes, AWS
"""

CV_BYTES = CV_TEXT.encode("utf-8")


class _PersistentUnitOfWork(InMemoryUnitOfWork):
    """An in-memory UoW whose committed rows survive across requests.

    `InMemoryUnitOfWork` builds a fresh session per
    transaction — right for unit tests of a single use-case
    call, but it loses state between HTTP requests, which
    hides the list/variant/render chain. This subclass
    seeds each transaction from one shared session and
    harvests it on exit.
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
        # Rollback already discarded anything uncommitted, so
        # whatever is left here is durable.
        if session is not None:
            self._shared_session.committed = {
                table: list(rows) for table, rows in session.committed.items()
            }


def _build_client(
    settings: Settings, storage: LocalStorage, shared_session: MemorySession
) -> TestClient:
    app = create_app(settings)
    # The in-memory repositories are the only persistence right
    # now, so cross-request state (the list/variant/render
    # chain) lives in one shared session.
    app.dependency_overrides[resumes.get_uow] = lambda: _PersistentUnitOfWork(
        shared_session
    )
    app.dependency_overrides[resumes.get_storage] = lambda: storage
    app.dependency_overrides[resumes.get_parser] = lambda: CompositeDocumentParser()
    # The real renderer and validator: Chromium is installed in
    # this environment, so the render endpoint is exercised for
    # real, not against a stub.
    app.dependency_overrides[resumes.get_renderer] = lambda: PlaywrightResumeRenderer()
    app.dependency_overrides[resumes.get_ats_validator] = lambda: _RealAtsValidator()
    return TestClient(app)


class _RealAtsValidator:
    """The production validator, adapted to the application port."""

    async def validate(self, pdf_bytes: bytes, *, filename: str) -> dict[str, object]:
        report = await asyncio.to_thread(
            validate_ats_artifact, pdf_bytes, filename=filename
        )
        return report.as_dict()


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def cipher() -> AesGcmCipher:
    return AesGcmCipher(EnvMasterKeyProvider(TEST_MASTER_KEY))


@pytest.fixture
def shared_session() -> MemorySession:
    """The session every request's UoW is seeded from."""
    return MemorySession()


@pytest.fixture
def client(
    settings: Settings,
    storage_root: Path,
    cipher: AesGcmCipher,
    shared_session: MemorySession,
) -> TestClient:
    storage = LocalStorage(root=storage_root, cipher=cipher)
    with _build_client(settings, storage, shared_session) as test_client:
        yield test_client


def _upload(client: TestClient) -> str:
    """Upload the CV and return its resume id."""
    response = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _tailor(shared_session: MemorySession, resume_id: str) -> None:
    """Tailor the uploaded CV, outside the HTTP layer.

    Tailoring has no endpoint in this wave, so the test
    drives the use case directly against the same shared
    session the API uses.
    """

    async def _run() -> None:
        async with _PersistentUnitOfWork(shared_session) as uow:
            blocks = extract_blocks(CV_TEXT)
            experience = next(
                block for block in blocks if block.heading == "EXPERIENCE"
            )
            await tailor_resume(
                uow=uow,
                request=TailoringRequest(
                    candidate_id=DEFAULT_CANDIDATE_ID,
                    resume_id=resume_id,
                    job_description="Senior AI backend engineer",
                    instructions="lead with the experience",
                ),
                operations=(
                    EmphasizeProject(block_id=experience.id),
                    ReorderBullets(
                        block_id=experience.id,
                        bullet_ids=tuple(reversed(bullet_ids(experience))),
                    ),
                ),
                prompt_version="tailoring-v1",
            )

    asyncio.run(_run())


# --- list ------------------------------------------------------------------


def test_list_is_empty_for_a_new_candidate(client: TestClient) -> None:
    response = client.get("/api/resumes")
    assert response.status_code == 200
    assert response.json() == []


def test_list_returns_the_upload_and_its_variant(
    client: TestClient,
) -> None:
    resume_id = _upload(client)
    created = client.post(
        f"/api/resumes/{resume_id}/versions",
        json={"label": "AI Backend CV"},
    )
    assert created.status_code == 201

    response = client.get("/api/resumes")
    assert response.status_code == 200
    listed = response.json()
    assert len(listed) == 2
    by_id = {entry["id"]: entry for entry in listed}
    assert by_id[resume_id]["kind"] == "original"
    assert by_id[resume_id]["label"] == "cv.txt"
    assert by_id[resume_id]["filename"] == "cv.txt"
    assert by_id[resume_id]["is_scanned"] is False
    assert by_id[resume_id]["page_count"] is None
    assert by_id[resume_id]["content_hash"] == hashlib.sha256(CV_BYTES).hexdigest()
    assert by_id[resume_id]["size_bytes"] == len(CV_BYTES)
    variant_id = created.json()["id"]
    assert by_id[variant_id]["kind"] == "variant"
    assert by_id[variant_id]["label"] == "AI Backend CV"


# --- variants (§2.4.2) -------------------------------------------------------


def test_create_a_variant_of_the_original(client: TestClient) -> None:
    resume_id = _upload(client)
    response = client.post(
        f"/api/resumes/{resume_id}/versions",
        json={"label": "AI Backend CV"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["id"]
    assert body["id"] != resume_id
    assert body["kind"] == "variant"
    assert body["label"] == "AI Backend CV"
    # The variant shares the original's stored document.
    assert body["filename"] == "cv.txt"
    assert body["size_bytes"] == len(CV_BYTES)


def test_a_variant_cannot_be_derived_from_a_variant(
    client: TestClient,
) -> None:
    resume_id = _upload(client)
    first = client.post(
        f"/api/resumes/{resume_id}/versions",
        json={"label": "AI Backend CV"},
    )
    assert first.status_code == 201
    second = client.post(
        f"/api/resumes/{first.json()['id']}/versions",
        json={"label": "AI Fullstack CV"},
    )
    assert second.status_code == 422
    body = second.json()
    assert body["code"] == "permanent"
    assert "original" in body["detail"].lower()


def test_a_variant_of_a_missing_resume_is_refused(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/resumes/resume-does-not-exist/versions",
        json={"label": "AI Backend CV"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "permanent"


def test_an_empty_label_is_refused(client: TestClient) -> None:
    resume_id = _upload(client)
    response = client.post(
        f"/api/resumes/{resume_id}/versions",
        json={"label": ""},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "request_invalid"


# --- render (§2.4.5) ---------------------------------------------------------


def test_render_pdf_without_a_tailored_version_is_refused(
    client: TestClient,
) -> None:
    resume_id = _upload(client)
    response = client.post(f"/api/resumes/{resume_id}/pdf")
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "permanent"
    assert "tailoring" in body["detail"].lower()


def test_render_pdf_of_a_missing_resume_is_refused(
    client: TestClient,
) -> None:
    response = client.post("/api/resumes/resume-does-not-exist/pdf")
    assert response.status_code == 422
    assert response.json()["code"] == "permanent"


def test_render_pdf_returns_a_real_ats_safe_pdf(
    client: TestClient,
    shared_session: MemorySession,
    storage_root: Path,
    cipher: AesGcmCipher,
) -> None:
    resume_id = _upload(client)
    _tailor(shared_session, resume_id)

    response = client.post(f"/api/resumes/{resume_id}/pdf")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/pdf")
    pdf_bytes = response.content
    assert pdf_bytes.startswith(b"%PDF-")
    # The artifact is ATS-safe: re-parsing it yields the CV's text.
    report = validate_ats_artifact(pdf_bytes, filename="resume.pdf")
    assert report.valid, report.violations
    assert report.page_count <= 2
    # The response carries the render's identity as headers.
    assert response.headers["X-Resume-Version-Id"]
    assert response.headers["X-Stored-Object-Id"].startswith("resume-pdf-")
    assert response.headers["X-Ats-Safe"] == "true"

    # The artifact is stored, encrypted at rest.
    storage = LocalStorage(root=storage_root, cipher=cipher)
    object_id = response.headers["X-Stored-Object-Id"]
    recovered = asyncio.run(storage.get(object_id, owner=DEFAULT_CANDIDATE_ID))
    assert recovered == pdf_bytes
    blobs = sorted(storage_root.glob("*.blob"))
    assert blobs, "the rendered PDF was not stored"
    assert pdf_bytes not in blobs[0].read_bytes()


def test_the_rendered_pdf_carries_the_tailored_text(
    client: TestClient, shared_session: MemorySession
) -> None:
    resume_id = _upload(client)
    _tailor(shared_session, resume_id)

    response = client.post(f"/api/resumes/{resume_id}/pdf")
    assert response.status_code == 200
    # The tailored text was rendered, not the raw upload: the
    # experience bullets were reordered by the tailoring, so
    # the last bullet now leads.
    parsed = asyncio.run(
        PdfDocumentParser().parse(response.content, filename="resume.pdf")
    )
    assert parsed.text
    assert parsed.text.index("Mentored three engineers") < parsed.text.index(
        "Designed the job-matching"
    )
