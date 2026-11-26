"""Integration tests for the resume API: upload, read, replace and delete.

These run against the real application factory with the real
use case, the real parsers and the real encrypted local
storage; only the UnitOfWork is swapped for the in-memory
one. The behaviours pinned here are the ones the upload UI
depends on: an oversized upload is refused with 413, an
`.exe` renamed to `.pdf` is refused on its magic bytes, the
bytes on disk are never the plaintext CV, and re-uploading
the same CV is a no-op that returns the same resume.

The management contract is pinned the same way. A replace
keeps the resume's id and swaps the file behind it; a delete
removes the row and frees the object only once nothing else
references it. Both are refused with a 409 while a version
still quotes the document, and every id that is not this
candidate's is the same 404 as one that was never issued.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from _persistent_uow import PersistentUnitOfWork
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, ResumeId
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

#: A second, different CV: two bytes exist so a replace can be told which
#: of them it is being handed.
CV_TEXT_ALT = """\
Jane Candidate
Staff Data Engineer

SUMMARY
-------
Data engineer with 6 years building streaming pipelines and the
warehouses they feed. Cares about reproducible ELT and cheap queries.

EXPERIENCE
----------
Staff Data Engineer, Acme Systems (2022 - present)
- Rebuilt the nightly batch into a streaming Kafka pipeline
- Cut warehouse spend by 40% without losing a single dashboard

Data Engineer, Widgets Inc (2019 - 2022)
- Modelled the billing warehouse and its dbt tests

SKILLS
------
Python, SQL, dbt, Kafka, Airflow, Spark
"""

CV_BYTES_ALT = CV_TEXT_ALT.encode("utf-8")

#: A well-formed UUID that no upload can ever own. The 404 must not
#: distinguish it from another candidate's id, and this way the
#: assertion holds against the SQL store too, where a non-UUID id is a
#: database error rather than a scoped miss.
UNKNOWN_RESUME_ID = "00000000-0000-0000-0000-000000000000"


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
    app.dependency_overrides[resumes.get_uow] = lambda: PersistentUnitOfWork(
        shared_session
    )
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
def strict_client(
    settings: Settings, storage_root: Path, cipher: AesGcmCipher
) -> TestClient:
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
    object_id = blobs[0].stem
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


# --- the extraction record ------------------------------------------------------------


def test_an_extraction_failure_is_listed_and_a_retry_clears_it(
    settings: Settings, storage_root: Path, cipher: AesGcmCipher
) -> None:
    """The resume summary carries the last extraction failure.

    The wizard polls for the profile an extraction run produces; the
    summary's `extraction_error` is how it learns the run died instead
    of waiting out its timeout. Asking for a new run supersedes the
    record of the last one.
    """
    storage = LocalStorage(root=storage_root, cipher=cipher)
    app = create_app(settings)
    shared_session = MemorySession()
    app.dependency_overrides[resumes.get_uow] = lambda: PersistentUnitOfWork(
        shared_session
    )
    app.dependency_overrides[resumes.get_storage] = lambda: storage
    app.dependency_overrides[resumes.get_parser] = lambda: CompositeDocumentParser()
    client = TestClient(app)

    upload = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert upload.status_code == 201
    resume_id = upload.json()["id"]
    assert upload.json()["id"]

    async def record_failure() -> None:
        # Written the way the worker writes it after a failed run.
        async with PersistentUnitOfWork(shared_session) as uow:
            await uow.repositories.resumes.record_extraction_error(
                ResumeId(resume_id),
                candidate_id=DEFAULT_CANDIDATE_ID,
                error="provider timed out",
                failed_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
            )
            await uow.commit()

    asyncio.run(record_failure())

    listed = client.get("/api/resumes")
    assert listed.status_code == 200
    (item,) = [entry for entry in listed.json() if entry["id"] == resume_id]
    assert item["extraction_error"] == "provider timed out"
    assert item["extraction_failed_at"] is not None

    retry = client.post(f"/api/resumes/{resume_id}/extract-profile")
    assert retry.status_code == 202

    relisted = client.get("/api/resumes")
    (item,) = [entry for entry in relisted.json() if entry["id"] == resume_id]
    assert item["extraction_error"] is None
    assert item["extraction_failed_at"] is None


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


# --- reading the stored document -------------------------------------------------


def test_the_stored_document_comes_back_byte_for_byte(client: TestClient) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert uploaded.status_code == 201
    resume_id = uploaded.json()["id"]
    response = client.get(f"/api/resumes/{resume_id}/file")
    assert response.status_code == 200
    assert response.content == CV_BYTES
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    # Inline, not an attachment: the UI opens the file in a tab.
    assert response.headers["content-disposition"] == 'inline; filename="cv.txt"'
    # The browser is told not to guess a second content type from the
    # bytes, which is what makes the pinned one below the final word.
    assert response.headers["x-content-type-options"] == "nosniff"


def test_a_declared_content_type_the_parser_never_accepts_is_answered_as_bytes(
    client: TestClient,
) -> None:
    """A `.txt` is stored whatever type the browser declared, so the
    stored value is the candidate's word rather than a fact about the
    document. Serving it back would let that word turn a text file into
    markup on this origin, so the endpoint answers with opaque bytes
    instead."""
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/html")},
    )
    assert uploaded.status_code == 201
    resume_id = uploaded.json()["id"]

    response = client.get(f"/api/resumes/{resume_id}/file")
    assert response.status_code == 200
    assert response.content == CV_BYTES
    # Opaque, and the browser is not invited to reinterpret it.
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_file_of_an_unknown_resume_is_a_scoped_404(client: TestClient) -> None:
    response = client.get(f"/api/resumes/{UNKNOWN_RESUME_ID}/file")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "resume_not_found"
    assert body["detail"] == f"no resume {UNKNOWN_RESUME_ID!r} for this candidate"
    # The refusal never echoes anything about the document asked for.
    assert "content" not in body
    assert "content_hash" not in body


# --- replacement ------------------------------------------------------------


def test_replacing_the_file_keeps_the_resume_and_swaps_the_bytes(
    client: TestClient,
) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert uploaded.status_code == 201
    resume_id = uploaded.json()["id"]
    replacement = _make_pdf(CV_TEXT.splitlines())

    response = client.put(
        f"/api/resumes/{resume_id}",
        files={"file": ("new-cv.pdf", replacement, "application/pdf")},
    )
    assert response.status_code == 200
    body = response.json()
    # The same resume carries the new file: the id survives, the bytes do not.
    assert body["id"] == resume_id
    assert body["filename"] == "new-cv.pdf"
    assert body["content_hash"] == hashlib.sha256(replacement).hexdigest()
    assert body["size_bytes"] == len(replacement)
    assert body["kind"] == "original"
    # The summary the screen reads, with what the caller should say: this
    # replacement stored new bytes, and the parser had nothing to add.
    assert body["already_stored"] is False
    assert body["warnings"] == []

    listed = client.get("/api/resumes").json()
    assert [row["id"] for row in listed] == [resume_id]
    assert listed[0]["filename"] == "new-cv.pdf"
    assert listed[0]["content_hash"] == body["content_hash"]

    served = client.get(f"/api/resumes/{resume_id}/file")
    assert served.status_code == 200
    assert served.content == replacement
    assert served.headers["content-type"] == "application/pdf"


def test_replacing_an_unknown_resume_is_a_scoped_404(client: TestClient) -> None:
    response = client.put(
        f"/api/resumes/{UNKNOWN_RESUME_ID}",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "resume_not_found"
    assert body["detail"] == f"no resume {UNKNOWN_RESUME_ID!r} for this candidate"


def test_replacing_with_the_bytes_already_stored_stores_nothing_new(
    client: TestClient,
) -> None:
    """The candidate hands back the file they already uploaded.

    Nothing new is written and no object is freed, but the file is
    re-parsed and the answer says the bytes were already there, rather
    than reporting a silent success that changed nothing.
    """
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert uploaded.status_code == 201
    resume_id = uploaded.json()["id"]

    response = client.put(
        f"/api/resumes/{resume_id}",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == resume_id
    assert body["already_stored"] is True
    assert body["content_hash"] == hashlib.sha256(CV_BYTES).hexdigest()
    # The parse still says what it found, so a re-upload of the same file
    # is what refreshes metadata an older parser got wrong.
    assert body["page_count"] is None
    assert client.get(f"/api/resumes/{resume_id}/file").content == CV_BYTES


def test_a_resume_with_a_version_cannot_be_replaced(client: TestClient) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    version = client.post(
        f"/api/resumes/{resume_id}/versions", json={"label": "General AI"}
    )
    assert version.status_code == 201

    response = client.put(
        f"/api/resumes/{resume_id}",
        files={
            "file": ("new-cv.pdf", _make_pdf(CV_TEXT.splitlines()), "application/pdf")
        },
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "resume_has_versions"
    assert body["detail"] == (
        "delete the versions made from this resume first, then replace the file"
    )
    # The details are ids and a count, never the document itself.
    assert body["resume_id"] == resume_id
    assert body["children"] == 1

    # Nothing was written: the candidate still sees the file they uploaded.
    listed = client.get("/api/resumes").json()
    original = next(row for row in listed if row["id"] == resume_id)
    assert original["filename"] == "cv.txt"
    assert original["content_hash"] == hashlib.sha256(CV_BYTES).hexdigest()
    assert original["size_bytes"] == len(CV_BYTES)
    assert client.get(f"/api/resumes/{resume_id}/file").content == CV_BYTES


def test_replacing_with_bytes_another_resume_already_has_is_refused(
    client: TestClient,
) -> None:
    first = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    first_id = first.json()["id"]
    second = client.post(
        "/api/resumes",
        files={"file": ("cv-alt.txt", CV_BYTES_ALT, "text/plain")},
    )
    second_id = second.json()["id"]
    assert second_id != first_id

    response = client.put(
        f"/api/resumes/{second_id}",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "resume_duplicate_bytes"
    assert body["detail"] == "another resume already has these bytes"
    assert body["existing_resume_id"] == first_id
    assert body["resume_id"] == second_id

    listed = client.get("/api/resumes").json()
    assert {row["id"]: row["filename"] for row in listed} == {
        first_id: "cv.txt",
        second_id: "cv-alt.txt",
    }


def test_an_exe_renamed_to_pdf_is_refused_on_a_replace(client: TestClient) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    exe_bytes = (
        b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00"
        b"\xb8\x00\x00\x00\x00\x00\x00\x00\x40\x00\x00\x00\x00\x00\x00\x00"
    )
    response = client.put(
        f"/api/resumes/{resume_id}",
        files={"file": ("malware.pdf", exe_bytes, "application/pdf")},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "permanent"
    assert "magic" in body["detail"].lower()
    # Refused before anything was stored: the original bytes are untouched.
    assert client.get(f"/api/resumes/{resume_id}/file").content == CV_BYTES


def test_an_oversize_replace_is_rejected_with_413(strict_client: TestClient) -> None:
    uploaded = strict_client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    payload = b"x" * (1024 * 1024 + 1)
    response = strict_client.put(
        f"/api/resumes/{resume_id}",
        files={"file": ("big.pdf", payload, "application/pdf")},
    )
    assert response.status_code == 413
    body = response.json()
    # The same cap, in the same words, as the upload endpoint's.
    assert body["code"] == "upload_too_large"
    assert body["status"] == 413
    assert body["title"] == "File too large"
    assert body["size_bytes"] == len(payload)
    assert body["max_bytes"] == 1024 * 1024
    assert strict_client.get(f"/api/resumes/{resume_id}/file").content == CV_BYTES


# --- deletion ---------------------------------------------------------------


def test_deleting_a_resume_removes_it_and_its_blob(
    client: TestClient, storage_root: Path
) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    blobs = list(storage_root.glob("*.blob"))
    assert len(blobs) == 1
    blob = blobs[0]
    assert blob.exists()

    response = client.delete(f"/api/resumes/{resume_id}")
    assert response.status_code == 204
    assert response.content == b""
    assert client.get("/api/resumes").json() == []
    assert client.get(f"/api/resumes/{resume_id}/file").status_code == 404
    # The row is gone and nothing references the object, so the bytes go too.
    assert not blob.exists()
    assert list(storage_root.glob("*.blob")) == []


def test_deleting_a_variant_keeps_the_object_the_original_still_serves(
    client: TestClient, storage_root: Path
) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    version = client.post(
        f"/api/resumes/{resume_id}/versions", json={"label": "General AI"}
    )
    assert version.status_code == 201
    variant_id = version.json()["id"]

    # A variant points at the original's object rather than a copy.
    shared = sorted(storage_root.glob("*.blob"))
    assert len(shared) == 1
    assert client.get(f"/api/resumes/{resume_id}/file").content == CV_BYTES

    assert client.delete(f"/api/resumes/{variant_id}").status_code == 204
    # The original still references the object, so the bytes survive.
    assert sorted(storage_root.glob("*.blob")) == shared
    assert client.get(f"/api/resumes/{resume_id}/file").content == CV_BYTES
    assert [row["id"] for row in client.get("/api/resumes").json()] == [resume_id]


def test_a_variant_is_deletable_and_then_the_original_is_too(
    client: TestClient,
) -> None:
    """A derived document is deletable, which is what frees the original.

    The variant carries the derived shape - a label and a parent - and is
    the row the Resumes page leaves behind when the candidate changes
    their mind. Only once it is gone does the original have nothing left
    depending on it.
    """
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    version = client.post(
        f"/api/resumes/{resume_id}/versions", json={"label": "Backend Focus"}
    )
    assert version.status_code == 201
    assert version.json()["kind"] == "variant"
    assert version.json()["label"] == "Backend Focus"

    assert client.delete(f"/api/resumes/{version.json()['id']}").status_code == 204
    assert client.delete(f"/api/resumes/{resume_id}").status_code == 204
    assert client.get("/api/resumes").json() == []


def test_a_resume_with_a_version_cannot_be_deleted(client: TestClient) -> None:
    uploaded = client.post(
        "/api/resumes",
        files={"file": ("cv.txt", CV_BYTES, "text/plain")},
    )
    resume_id = uploaded.json()["id"]
    version = client.post(
        f"/api/resumes/{resume_id}/versions", json={"label": "General AI"}
    )
    assert version.status_code == 201

    response = client.delete(f"/api/resumes/{resume_id}")
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "resume_has_versions"
    assert body["detail"] == "delete the versions made from this resume first"
    assert body["resume_id"] == resume_id
    assert body["children"] == 1

    assert {row["id"] for row in client.get("/api/resumes").json()} == {
        resume_id,
        version.json()["id"],
    }


def test_deleting_an_unknown_resume_is_a_scoped_404(client: TestClient) -> None:
    response = client.delete(f"/api/resumes/{UNKNOWN_RESUME_ID}")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "resume_not_found"
    assert body["detail"] == f"no resume {UNKNOWN_RESUME_ID!r} for this candidate"
