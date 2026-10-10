"""Integration tests for `POST /api/resumes`: the upload contract.

These run against the real application factory with the real
use case, the real parsers and the real encrypted local
storage; only the UnitOfWork is swapped for the in-memory
one. The behaviours pinned here are the ones the upload UI
depends on: an oversized upload is refused with 413, an
`.exe` renamed to `.pdf` is refused on its magic bytes, the
bytes on disk are never the plaintext CV, and re-uploading
the same CV is a no-op that returns the same resume.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from _persistent_uow import PersistentUnitOfWork
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.crypto.document_parser import CompositeDocumentParser
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.storage.local import LocalStorage
from app.interfaces.api.app import create_app
from app.interfaces.api.routers import resumes

pytestmark = [pytest.mark.integration, pytest.mark.api]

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


def _make_pdf(lines: list[str]) -> bytes:
    """A real one-page PDF with a text layer, built in-repo."""
    import io

    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    y = 780.0
    for line in lines:
        pdf.drawString(72, y, line)
        y -= 14
    pdf.save()
    return buffer.getvalue()


def _build_client(settings: Settings, storage: LocalStorage) -> TestClient:
    app = create_app(settings)
    # The factory registers the real router and the scaffold
    # no longer declares POST /api/resumes, so only the
    # dependencies need overriding here.
    # One shared session per test: the in-memory repositories
    # are the only persistence right now, so cross-request
    # state (the dedupe guarantee) lives here.
    shared_session = MemorySession()
    app.dependency_overrides[resumes.get_uow] = lambda: PersistentUnitOfWork(shared_session)
    app.dependency_overrides[resumes.get_storage] = lambda: storage
    app.dependency_overrides[resumes.get_parser] = lambda: CompositeDocumentParser()
    return TestClient(app)


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def cipher() -> AesGcmCipher:
    return AesGcmCipher(EnvMasterKeyProvider(TEST_MASTER_KEY))


@pytest.fixture
def client(settings: Settings, storage_root: Path, cipher: AesGcmCipher) -> TestClient:
    storage = LocalStorage(root=storage_root, cipher=cipher)
    with _build_client(settings, storage) as test_client:
        yield test_client


@pytest.fixture
def strict_client(settings: Settings, storage_root: Path, cipher: AesGcmCipher) -> TestClient:
    """A client whose upload cap is 1 MiB, for the oversize test."""
    tight = settings.model_copy(deep=True)
    tight.storage.max_upload_mb = 1
    storage = LocalStorage(root=storage_root, cipher=cipher)
    with _build_client(tight, storage) as test_client:
        yield test_client


# --- happy path --------------------------------------------------------------


def test_upload_stores_the_cv_and_returns_the_resume(client: TestClient) -> None:
    response = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["filename"] == "cv.txt"
    assert body["content_type"] == "text/plain"
    assert body["content_hash"] == hashlib.sha256(CV_BYTES).hexdigest()
    assert body["size_bytes"] == len(CV_BYTES)
    assert body["is_scanned"] is False
    assert body["page_count"] is None
    assert body["warnings"] == []
    assert body["already_stored"] is False
    assert body["id"]
    # The extracted text is not echoed back.
    assert "text" not in body


def test_upload_a_real_pdf(client: TestClient) -> None:
    pdf_bytes = _make_pdf(CV_TEXT.splitlines())
    response = client.post(
        "/api/resumes",
        files={"file": ("cv.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["filename"] == "cv.pdf"
    assert body["content_type"] == "application/pdf"
    assert len(body["content_hash"]) == 64
    assert body["size_bytes"] == len(pdf_bytes)
    assert body["page_count"] == 1
    assert body["is_scanned"] is False
    assert body["warnings"] == []


# --- size cap ----------------------------------------------------------------


def test_oversize_upload_is_rejected_with_413(strict_client: TestClient) -> None:
    payload = b"x" * (1024 * 1024 + 1)
    response = strict_client.post(
        "/api/resumes",
        files={"file": ("big.pdf", payload, "application/pdf")},
    )
    assert response.status_code == 413
    body = response.json()
    assert body["code"] == "upload_too_large"
    assert body["status"] == 413
    assert body["title"] == "File too large"
    assert body["size_bytes"] == len(payload)
    assert body["max_bytes"] == 1024 * 1024
    assert response.headers.get("X-Trace-Id")
    assert body["trace_id"]


# --- format validation ---------------------------------------------------------


def test_an_exe_renamed_to_pdf_is_rejected_on_its_magic_bytes(
    client: TestClient,
) -> None:
    # A real DOS/PE header: the extension says .pdf, the bytes say .exe.
    exe_bytes = (
        b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00"
        b"\xb8\x00\x00\x00\x00\x00\x00\x00\x40\x00\x00\x00\x00\x00\x00\x00"
    )
    response = client.post(
        "/api/resumes",
        files={"file": ("malware.pdf", exe_bytes, "application/pdf")},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "permanent"
    assert "magic" in body["detail"].lower()
    assert response.headers.get("X-Trace-Id")


def test_an_unsupported_extension_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/resumes",
        files={"file": ("cv.exe", b"MZ\x90\x00\x03\x00", "application/octet-stream")},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "permanent"
    assert "unsupported" in body["detail"].lower()


def test_an_empty_upload_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/resumes",
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "permanent"


# --- encryption at rest ----------------------------------------------------------


def test_the_stored_blob_is_encrypted_at_rest(
    client: TestClient, storage_root: Path, cipher: AesGcmCipher
) -> None:
    response = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert response.status_code == 201
    blobs = sorted(storage_root.glob("*.blob"))
    assert len(blobs) == 1
    at_rest = blobs[0].read_bytes()
    # The plaintext CV must not appear in the file on disk.
    assert CV_BYTES not in at_rest
    assert at_rest != CV_BYTES
    # The envelope format, and a round trip under the recorded owner.
    assert at_rest.startswith(b"v1.")
    content_hash = hashlib.sha256(CV_BYTES).hexdigest()
    object_id = f"resume-{content_hash[:32]}"
    storage = LocalStorage(root=storage_root, cipher=cipher)
    recovered = asyncio.run(storage.get(object_id, owner=DEFAULT_CANDIDATE_ID))
    assert recovered == CV_BYTES


# --- dedupe ----------------------------------------------------------------------


def test_duplicate_upload_returns_the_same_resume(client: TestClient) -> None:
    first = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert first.status_code == 201
    # Same bytes under a different name: the content hash decides.
    second = client.post(
        "/api/resumes",
        files={"file": ("cv-renamed.txt", CV_BYTES, "text/plain")},
    )
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["already_stored"] is True
    # The originally registered filename is returned, not the new one.
    assert second.json()["filename"] == "cv.txt"


# --- trace ids ---------------------------------------------------------------------


def test_every_response_carries_a_trace_id(client: TestClient) -> None:
    ok = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert ok.status_code == 201
    assert ok.headers.get("X-Trace-Id")
    rejected = client.post(
        "/api/resumes",
        files={"file": ("cv.exe", b"MZ\x90\x00", "application/octet-stream")},
    )
    assert rejected.status_code == 422
    assert rejected.headers.get("X-Trace-Id")
    assert rejected.json()["trace_id"]
