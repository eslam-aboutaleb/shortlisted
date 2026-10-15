"""Resume upload, selection and rendering (§2.4.2, §2.4.5).

The upload path is the trust boundary for the whole
resume pipeline: the file is parsed by the injected
`DocumentParser`, stored encrypted, and only then
recorded as an immutable `ResumeDocument`. Everything
downstream - variants, tailoring, rendering - reads
the stored text, never the file.

The selection surface (§2.4.2) lists the candidate's
resumes and derives labelled variants of the original
upload. The render surface (§2.4.5) turns the latest
tailored version into an ATS-safe PDF: the use case
renders, validates and stores the artifact, and the
endpoint returns the PDF bytes with the render's
identity in response headers, so the UI can preview
or download without a second round trip.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.application.candidate.ingest_cv import (
    upload_resume as upload_resume_use_case,
)
from app.application.resume.render import (
    AtsArtifactValidator,
    ResumeRenderer,
)
from app.application.resume.render import (
    render_resume_pdf as render_resume_pdf_use_case,
)
from app.application.resume.variants import (
    create_resume_variant as create_resume_variant_use_case,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ResumeId
from app.domain.ports import Storage, UnitOfWork
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.resume.ats_validation import (
    validate_ats_artifact,
)
from app.infrastructure.resume.rendering import PlaywrightResumeRenderer
from app.interfaces.api.middleware.errors import (
    PROBLEM_TYPE,
    problem,
    trace_id_of,
)
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/resumes", tags=["resumes"])

logger = logging.getLogger(__name__)

#: The upload field, as a type alias: an `Annotated`
#: marker keeps the `File(...)` call out of the
#: endpoint's argument defaults, where it would trip
#: B008.
UploadFileField = Annotated[UploadFile, File()]


def get_uow() -> UnitOfWork:
    """FastAPI dependency: a transaction boundary."""
    return SqlAlchemyUnitOfWork()


def _enqueue_extraction(
    *,
    candidate_id: str,
    resume_id: str,
    user_id: str | None,
) -> None:
    """Publish the profile extraction this upload is waiting on.

    The upload commits the document and returns; the extraction runs on the
    worker so the wizard's poll sees the profile when the model call has
    finished, and an upload that outlives the browser session still extracts.

    A broker that refuses the publish is logged, not raised: the CV is stored
    either way, and failing a successful upload would tell the candidate their
    file was rejected when it was not. The router re-enqueues on a re-upload.
    """
    from app.workers.names import PROFILES_TASK

    try:
        from app.infrastructure.queue.celery_app import celery_app

        celery_app.send_task(
            PROFILES_TASK,
            kwargs={
                "payload": {
                    "candidate_id": candidate_id,
                    "resume_id": resume_id,
                    "user_id": user_id,
                }
            },
        )
    except Exception:
        logger.warning(
            "profile extraction could not be enqueued; re-upload the CV to retry",
            exc_info=True,
            extra={"resume_id": resume_id},
        )


def get_storage(request: Request) -> Storage:
    """FastAPI dependency: encrypted local storage."""
    from app.infrastructure.crypto.cipher import (
        AesGcmCipher,
        EnvMasterKeyProvider,
    )
    from app.infrastructure.storage.local import LocalStorage

    settings = request.app.state.settings
    return LocalStorage(
        root=settings.storage.local_root,
        cipher=AesGcmCipher(EnvMasterKeyProvider(settings.security.master_key)),
    )


def get_parser() -> Any:
    """FastAPI dependency: the document parser."""
    from app.infrastructure.crypto.document_parser import (
        CompositeDocumentParser,
    )

    return CompositeDocumentParser()


Depends_uow = Depends(get_uow)
Depends_storage = Depends(get_storage)
Depends_parser = Depends(get_parser)


def get_renderer() -> ResumeRenderer:
    """FastAPI dependency: the tailored-resume renderer.

    Headless Chromium via Playwright - the browser
    already installed for the browser layer, so no
    extra system dependency is added.
    """
    return PlaywrightResumeRenderer()


def get_ats_validator() -> AtsArtifactValidator:
    """FastAPI dependency: the ATS artifact validator.

    Adapts the synchronous `validate_ats_artifact` to
    the async port, running pdfminer in a worker
    thread so a re-parse never blocks the loop.
    """
    return _AtsValidationAdapter()


Depends_renderer = Depends(get_renderer)
Depends_ats_validator = Depends(get_ats_validator)


class _AtsValidationAdapter:
    """The infrastructure validator, as the port type."""

    async def validate(self, pdf_bytes: bytes, *, filename: str) -> dict[str, Any]:
        report = await asyncio.to_thread(validate_ats_artifact, pdf_bytes, filename=filename)
        return report.as_dict()


class UploadResponse(BaseModel):
    """The stored resume as the API sees it."""

    id: str
    filename: str
    content_type: str
    content_hash: str
    size_bytes: int
    is_scanned: bool = False
    page_count: int | None = None
    #: Parser notes, e.g. a detected cover page.
    warnings: list[str] = Field(default_factory=list)
    #: True when the same bytes were already stored, so
    #: nothing was duplicated.
    already_stored: bool = False


class ResumeSummaryResponse(BaseModel):
    """A stored resume as the selection screen sees it."""

    id: str
    label: str
    kind: str
    filename: str
    content_hash: str
    size_bytes: int
    is_scanned: bool = False
    page_count: int | None = None


class VariantCreateRequest(BaseModel):
    """The label for a new variant (spec §27: General AI,
    AI Backend, AI Fullstack, ...)."""

    label: str = Field(min_length=1, max_length=120)


@router.post(
    "",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a CV",
)
async def upload_resume(
    *,
    request: Request,
    file: UploadFileField,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
    parser: Any = Depends_parser,
) -> Response:
    """Upload a CV for parsing and storage.

    The parser decides whether the format is supported
    and whether the file is a scanned image; the use
    case stores it encrypted and dedupes by the
    content hash, so re-uploading the same CV is a
    no-op rather than a duplicate. An unsupported
    extension or a bad magic number fails here, before
    anything is written.
    """
    data = await file.read()
    max_bytes = request.app.state.settings.storage.max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        # Refused before parsing or storage: an
        # oversize upload is a client error with a
        # precise, quotable body.
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content=problem(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                title="File too large",
                detail=(f"the upload is {len(data)} bytes, over the {max_bytes} byte cap"),
                code="upload_too_large",
                trace_id=trace_id_of(request),
                extra={
                    "size_bytes": len(data),
                    "max_bytes": max_bytes,
                },
            ),
            media_type=PROBLEM_TYPE,
        )
    async with uow:
        result = await upload_resume_use_case(
            uow=uow,
            storage=storage,
            parser=parser,
            candidate_id=principal.candidate_id,
            filename=file.filename or "",
            content_type=file.content_type or "",
            data=data,
        )
    document = result.document
    payload = UploadResponse(
        id=str(document.id),
        filename=document.filename,
        content_type=document.content_type,
        content_hash=document.content_hash,
        size_bytes=document.size_bytes,
        is_scanned=document.is_scanned,
        page_count=document.page_count,
        warnings=list(result.warnings),
        already_stored=result.already_stored,
    )
    if result.already_stored:
        # A duplicate is a success, not a creation: the
        # candidate already has these bytes.
        _enqueue_extraction(
            candidate_id=str(principal.candidate_id),
            resume_id=str(document.id),
            user_id=principal.user_id,
        )
        return JSONResponse(status_code=status.HTTP_200_OK, content=payload.model_dump())
    _enqueue_extraction(
        candidate_id=str(principal.candidate_id),
        resume_id=str(document.id),
        user_id=principal.user_id,
    )
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=payload.model_dump())


@router.get(
    "",
    response_model=list[ResumeSummaryResponse],
    summary="List the candidate's resumes",
)
async def list_resumes(
    *,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> list[ResumeSummaryResponse]:
    """Every resume of the candidate, uploads and
    derivations alike, oldest first."""
    async with uow:
        documents = await uow.repositories.resumes.list_for_candidate(
            candidate_id=principal.candidate_id
        )
    return [_summary(document) for document in documents]


@router.post(
    "/{resume_id}/versions",
    response_model=ResumeSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a labelled variant of the original upload",
)
async def create_version(
    *,
    resume_id: str,
    request: VariantCreateRequest,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> ResumeSummaryResponse:
    """Derive a labelled variant of the original upload (§2.4.2).

    Only an ORIGINAL can be derived from, and the chain
    is exactly one level deep, so a variant of a variant
    is refused.
    """
    async with uow:
        result = await create_resume_variant_use_case(
            uow=uow,
            candidate_id=principal.candidate_id,
            original_resume_id=ResumeId(resume_id),
            label=request.label,
        )
        document = await uow.repositories.resumes.get(
            result.resume.id, candidate_id=principal.candidate_id
        )
    if document is None:  # pragma: no cover - just committed
        raise PermanentError(
            "the created variant could not be read back",
            details={"resume_id": str(result.resume.id)},
        )
    return _summary(document)


@router.post(
    "/{resume_id}/pdf",
    summary="Render the latest tailored version to PDF",
)
async def render_pdf(
    *,
    resume_id: str,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
    renderer: ResumeRenderer = Depends_renderer,
    ats_validator: AtsArtifactValidator = Depends_ats_validator,
) -> Response:
    """Render the latest tailored version to an ATS-safe PDF (§2.4.5).

    Returns the PDF bytes (`application/pdf`) with the
    render's identity in headers: `X-Resume-Version-Id`,
    `X-Stored-Object-Id` and `X-Ats-Safe`. A resume with
    no tailored version yet is refused with an
    explanation that tailoring must run first.
    """
    async with uow:
        result = await render_resume_pdf_use_case(
            uow=uow,
            storage=storage,
            renderer=renderer,
            ats_validator=ats_validator,
            candidate_id=principal.candidate_id,
            resume_id=ResumeId(resume_id),
        )
    return Response(
        content=result.pdf_bytes,
        media_type="application/pdf",
        headers={
            "X-Resume-Version-Id": result.version.id,
            "X-Stored-Object-Id": result.stored_object.object_id,
            "X-Ats-Safe": "true",
        },
    )


def _summary(document: Any) -> ResumeSummaryResponse:
    """A stored document as the selection screen sees it."""
    return ResumeSummaryResponse(
        id=str(document.id),
        label=document.label or document.filename,
        kind=document.kind.value,
        filename=document.filename,
        content_hash=document.content_hash,
        size_bytes=document.size_bytes,
        is_scanned=document.is_scanned,
        page_count=document.page_count,
    )
