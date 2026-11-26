"""The tailoring round-trip (§2.4.8).

The full wave-3 flow over the real use cases:
upload a real reportlab PDF, extract a profile
with a scripted LLM, tailor with a valid
operation list, render with the real
Playwright renderer, and validate the artifact
with the real ATS validator.

The property this pins is round-trip fidelity:
the rendered PDF re-parses, and every fact the
extractor verified against the CV still appears
in the rendered text - because tailoring only
reorders and emphasizes, it must never lose a
word the candidate wrote.

It lives in `tests/browser/` under the `browser` marker, not in
`tests/integration/`, because its one heavy dependency is Chromium, not
a database: the UnitOfWork here is the in-memory one, so nothing opens
Postgres. That marker is what makes this test reachable where Chromium is
installed - `make test-browser` and the `browser` stage of `Dockerfile.test`
- and absent from the offline gate and the `runtime` image, which carry
none. Left `integration, api`-marked it ran only on a developer machine that
happened to have Chromium, and it is one of the three `chrome-headless-shell`
failures (see `Dockerfile.test`) that pushed the offline gate to deselect the
whole `integration` marker; relocating it here is the fix, and the assertions
below are unchanged.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from app.application.candidate.ingest_cv import (
    extract_profile,
    upload_resume,
)
from app.application.resume.render import render_resume_pdf
from app.application.resume.tailoring import tailor_resume
from app.domain.common.clock import FrozenClock, SequentialGenerator
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.resume import (
    EmphasizeProject,
    ReorderBullets,
    TailoringRequest,
    bullet_ids,
    extract_blocks,
)
from app.domain.resume.tailoring import operation_to_dict
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.crypto.document_parser import (
    CompositeDocumentParser,
    PdfDocumentParser,
)
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.infrastructure.resume.ats_validation import validate_ats_artifact
from app.infrastructure.resume.rendering import PlaywrightResumeRenderer
from app.infrastructure.storage.local import LocalStorage

pytestmark = pytest.mark.browser

#: A fixed 32-byte key: encryption tests must be hermetic and
#: reproducible, and the real master key never reaches a test.
TEST_MASTER_KEY = "0123456789abcdef0123456789abcdef"

#: The CV, as reportlab draws it. Every line the extractor
#: cites as evidence is a whole line here, so the
#: round-trip assertion is exact.
CV_LINES = [
    "Jane Candidate",
    "Senior Backend Engineer",
    "",
    "SUMMARY",
    "Backend engineer with 8 years of experience building distributed systems.",
    "",
    "EXPERIENCE",
    "Senior Backend Engineer, Acme Systems (2021 - present)",
    "- Designed the job-matching service that serves 2M requests a day",
    "- Cut p99 latency from 900ms to 120ms by moving hot paths to Go",
    "- Mentored three engineers to promotion",
    "",
    "SKILLS",
    "Python, Go, PostgreSQL, Redis",
]

#: The scripted extraction: two facts, each grounded in
#: one verbatim CV line.
EXTRACTION_PAYLOAD = {
    "candidate": {
        "full_name": "Jane Candidate",
        "email": "jane@example.com",
        "headline": "Senior Backend Engineer",
    },
    "facts": [
        {
            "title": "Designed the job-matching service",
            "category": "project",
            "organization": "Acme Systems",
            "evidence": [
                {
                    "excerpt": "Designed the job-matching service that serves 2M requests a day",
                    "start": 0,
                    "end": 60,
                    "section": "EXPERIENCE",
                }
            ],
        },
        {
            "title": "Cut p99 latency",
            "category": "project",
            "organization": "Acme Systems",
            "evidence": [
                {
                    "excerpt": "Cut p99 latency from 900ms to 120ms by moving hot paths to Go",
                    "start": 0,
                    "end": 60,
                    "section": "EXPERIENCE",
                }
            ],
        },
    ],
    "education": [],
}


def _make_cv_pdf() -> bytes:
    """A real, text-based PDF CV, built in-repo."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    y = 780.0
    for line in CV_LINES:
        if line:
            pdf.drawString(72, y, line)
        y -= 14
        if y < 72:
            pdf.showPage()
            y = 780.0
    pdf.save()
    return buffer.getvalue()


class _RealAtsValidator:
    """The production ATS validator, as the application port."""

    async def validate(self, pdf_bytes: bytes, *, filename: str) -> dict[str, object]:
        import asyncio

        report = await asyncio.to_thread(
            validate_ats_artifact, pdf_bytes, filename=filename
        )
        return report.as_dict()


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(
        root=tmp_path / "storage",
        cipher=AesGcmCipher(EnvMasterKeyProvider(TEST_MASTER_KEY)),
    )


@pytest.fixture
def id_generator() -> SequentialGenerator:
    return SequentialGenerator("roundtrip")


@pytest.fixture
def frozen_clock() -> FrozenClock:
    from datetime import UTC, datetime

    return FrozenClock(datetime(2024, 6, 1, 12, 0, tzinfo=UTC))


async def _run_roundtrip(
    storage: LocalStorage,
    id_generator: SequentialGenerator,
) -> dict[str, object]:
    """The full §2.4.8 flow, returning everything the assertions need."""
    parser = CompositeDocumentParser()
    llm = FakeLLMProvider()
    llm.when(purpose="extraction").returns(EXTRACTION_PAYLOAD)
    renderer = PlaywrightResumeRenderer()
    ats_validator = _RealAtsValidator()
    cv_pdf = _make_cv_pdf()

    async with InMemoryUnitOfWork() as uow:
        # 1. Upload the CV.
        upload = await upload_resume(
            uow=uow,
            storage=storage,
            parser=parser,
            candidate_id=DEFAULT_CANDIDATE_ID,
            filename="cv.pdf",
            content_type="application/pdf",
            data=cv_pdf,
        )
        await uow.commit()
        resume_id = upload.document.id

        # 2. Extract the profile with the scripted LLM.
        extraction = await extract_profile(
            uow=uow,
            llm=llm,
            candidate_id=DEFAULT_CANDIDATE_ID,
            resume_id=resume_id,
            id_factory=id_generator,
        )
        await uow.commit()

        # 3. Tailor with a valid operation list: emphasize the
        #    experience block and reverse its bullets.
        blocks = extract_blocks(upload.document.text)
        experience = next(block for block in blocks if block.heading == "EXPERIENCE")
        operations = (
            EmphasizeProject(block_id=experience.id),
            ReorderBullets(
                block_id=experience.id,
                bullet_ids=tuple(reversed(bullet_ids(experience))),
            ),
        )
        first = await tailor_resume(
            uow=uow,
            request=TailoringRequest(
                candidate_id=DEFAULT_CANDIDATE_ID,
                resume_id=resume_id,
                job_description="Senior AI backend engineer",
                instructions="lead with the experience",
            ),
            operations=operations,
            prompt_version="tailoring-v1",
        )
        # A second tailoring chains onto the first.
        second = await tailor_resume(
            uow=uow,
            request=TailoringRequest(
                candidate_id=DEFAULT_CANDIDATE_ID,
                resume_id=resume_id,
                job_description="Senior AI backend engineer",
                instructions="lead with the experience",
            ),
            operations=operations,
            prompt_version="tailoring-v2",
        )
        await uow.commit()

        # 4. Render the latest tailored version to PDF.
        result = await render_resume_pdf(
            uow=uow,
            storage=storage,
            renderer=renderer,
            ats_validator=ats_validator,
            candidate_id=DEFAULT_CANDIDATE_ID,
            resume_id=resume_id,
        )
        await uow.commit()

        version_rows = uow.session.committed_rows("resume_versions")
        return {
            "resume_id": resume_id,
            "extraction": extraction,
            "operations": operations,
            "first": first,
            "second": second,
            "result": result,
            "version_rows": version_rows,
            "storage": storage,
        }


@pytest.mark.asyncio
async def test_the_full_round_trip(
    storage: LocalStorage, id_generator: SequentialGenerator
) -> None:
    flow = await _run_roundtrip(storage, id_generator)
    result = flow["result"]
    first = flow["first"]
    second = flow["second"]
    version_rows = flow["version_rows"]

    # --- the version rows record the tailoring -------------------------
    assert len(version_rows) == 2
    first_row, second_row = version_rows
    assert first_row["resume_id"] == str(flow["resume_id"])
    assert first_row["parent_version_id"] is None
    assert first_row["version_number"] == 1
    assert first_row["operations"] == [
        operation_to_dict(operation) for operation in flow["operations"]
    ]
    assert first_row["prompt_version"] == "tailoring-v1"
    assert first_row["validation_report"]["valid"] is True
    # The second version chains onto the first.
    assert second_row["parent_version_id"] == first.version.id
    assert second_row["version_number"] == 2
    assert second_row["prompt_version"] == "tailoring-v2"

    # --- the render recorded itself on the latest version --------------
    assert result.version.id == second.version.id
    assert result.version.pdf_object_id is not None
    assert result.version.is_ats_safe is True
    assert result.version.validation_report["ats"]["valid"] is True
    # The claim report from tailoring is still the root of the record.
    assert result.version.validation_report["valid"] is True
    second_row = version_rows[-1]
    assert second_row["pdf_object_id"] == result.stored_object.object_id
    assert second_row["is_ats_safe"] is True

    # --- the artifact is stored, and stored encrypted ------------------
    stored = await flow["storage"].get(
        result.version.pdf_object_id, owner=DEFAULT_CANDIDATE_ID
    )
    assert stored == result.pdf_bytes

    # --- the rendered PDF re-parses ------------------------------------
    parsed = await PdfDocumentParser().parse(result.pdf_bytes, filename="resume.pdf")
    assert parsed.text.strip()
    assert parsed.page_count == 1
    assert not parsed.is_scanned

    # --- round-trip fidelity: every fact's key text survives -----------
    normalized_pdf = DEFAULT_NORMALIZER.normalize(parsed.text)
    for fact in flow["extraction"].facts:
        for span in fact.evidence:
            assert DEFAULT_NORMALIZER.normalize(span.excerpt) in normalized_pdf, (
                f"fact {fact.title!r} lost its evidence text in the render"
            )

    # --- ATS validation passes on the rendered artifact ----------------
    report = validate_ats_artifact(result.pdf_bytes, filename="cv.pdf")
    assert report.valid, report.violations
    assert report.page_count <= 2
    assert report.text_extractable
