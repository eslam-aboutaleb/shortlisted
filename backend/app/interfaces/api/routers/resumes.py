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

The management surface does the three things a candidate
does to a resume they already own: read the stored
document, replace the file behind it, and delete it.
Each is scoped by construction - the id comes from the
path, the candidate comes from the principal - and a
refusal says which of the two it is. A 404 never
distinguishes an unknown id from somebody else's, and the
409 is reserved for what still depends on the document,
because that is the only kind of refusal that clears
itself without a new file.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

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
from app.application.resume.conflict import ResumeConflictError, ResumeNotFoundError
from app.application.resume.delete_resume import delete_resume
from app.application.resume.history import read_resume_history
from app.application.resume.render import (
    AtsArtifactValidator,
    ResumeRenderer,
)
from app.application.resume.render import (
    render_resume_pdf as render_resume_pdf_use_case,
)
from app.application.resume.replace_resume import replace_resume
from app.application.resume.variants import (
    create_resume_variant as create_resume_variant_use_case,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ResumeId
from app.domain.ports import Storage, UnitOfWork
from app.domain.resume.resume import ResumeKind
from app.infrastructure.crypto.document_parser import SUPPORTED_CONTENT_TYPES
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.infrastructure.resume.rendering import PlaywrightResumeRenderer
from app.interfaces.api.middleware.errors import (
    PROBLEM_TYPE,
    problem,
    trace_id_of,
)
from app.interfaces.api.routers.deps import Depends_principal
from app.interfaces.api.schemas.resumes import ResumeHistoryItemResponse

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


def _parsing_mode(request: Request) -> Literal["server", "host"]:
    settings = request.app.state.settings
    configured = bool(settings.llm.api_key) or settings.llm.gateway_mode in {"proxy", "codex"}
    return (
        "server"
        if configured or getattr(request.app.state, "model_provider_injected", False)
        else "host"
    )


def _enqueue_extraction(
    *,
    request: Request,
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
    if _parsing_mode(request) == "host":
        return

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


async def _clear_extraction_record(
    uow: UnitOfWork,
    *,
    candidate_id: Any,
    resume_id: str,
) -> None:
    """Drop a previous run's failure when a new run is asked for.

    Enqueueing a fresh extraction supersedes the record of the last
    one: a poll during the new run must not read a failure that
    belongs to an attempt already retried. Called inside the request's
    unit of work, so the clear commits with the rest of the action.
    """
    await uow.repositories.resumes.record_extraction_error(
        ResumeId(resume_id),
        candidate_id=candidate_id,
        error=None,
        failed_at=None,
    )


def get_storage(request: Request) -> Storage:
    """FastAPI dependency: encrypted local storage."""
    from app.infrastructure.resume.services import build_resume_storage

    return build_resume_storage(request.app.state.settings)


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
    from app.infrastructure.resume.services import AtsValidationAdapter

    return AtsValidationAdapter()


Depends_renderer = Depends(get_renderer)
Depends_ats_validator = Depends(get_ats_validator)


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
    parsing_mode: Literal["server", "host"] = "server"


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
    #: Why the last profile-extraction run failed, `None` when it
    #: has not. A wizard polling for the profile reads this to stop
    #: waiting on a run that already died.
    extraction_error: str | None = None
    extraction_failed_at: datetime | None = None


class ProfileExtractionResponse(BaseModel):
    """The selected original CV was accepted for profile extraction."""

    resume_id: str
    parsing_mode: Literal["server", "host"] = "server"


class ReplaceResponse(ResumeSummaryResponse):
    """What the replacement left behind, plus what the caller should say.

    The same summary the selection screen reads, with the parser's notes
    and the "these bytes were already stored" flag. The upload endpoint
    answers with both on its own response; a replacement that kept them
    silent would tell a candidate nothing when the file they chose was
    the one already there, or when it had no text layer.
    """

    #: Parser notes, e.g. no text layer was detected.
    warnings: list[str] = Field(default_factory=list)
    #: True when the same bytes were already stored, so
    #: nothing was duplicated.
    already_stored: bool = False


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
    if len(data) > _max_upload_bytes(request):
        return _too_large(request, len(data))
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
        if result.already_stored:
            # The re-enqueued run supersedes whatever the last one
            # recorded on these bytes.
            await _clear_extraction_record(
                uow,
                candidate_id=principal.candidate_id,
                resume_id=str(result.document.id),
            )
            await uow.commit()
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
        parsing_mode=_parsing_mode(request),
    )
    if result.already_stored:
        # A duplicate is a success, not a creation: the
        # candidate already has these bytes.
        _enqueue_extraction(
            request=request,
            candidate_id=str(principal.candidate_id),
            resume_id=str(document.id),
            user_id=principal.user_id,
        )
        return JSONResponse(status_code=status.HTTP_200_OK, content=payload.model_dump())
    _enqueue_extraction(
        request=request,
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
    "/{resume_id}/extract-profile",
    response_model=ProfileExtractionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Extract the profile from a saved original CV",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such resume"}},
)
async def extract_profile_from_resume(
    resume_id: str,
    *,
    request: Request,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
) -> ProfileExtractionResponse | JSONResponse:
    """Rebuild the candidate profile from one of their saved original CVs."""
    resume_key = ResumeId(resume_id)
    async with uow:
        document = await uow.repositories.resumes.get(
            resume_key, candidate_id=principal.candidate_id
        )
        if document is None:
            return _not_found(request, ResumeNotFoundError.for_resume(resume_key).message)
        if document.kind is not ResumeKind.ORIGINAL:
            raise PermanentError(
                "profile extraction requires an original CV",
                details={"resume_id": resume_id},
            )
        await _clear_extraction_record(
            uow,
            candidate_id=principal.candidate_id,
            resume_id=resume_id,
        )
        await uow.commit()
    _enqueue_extraction(
        request=request,
        candidate_id=str(principal.candidate_id),
        resume_id=resume_id,
        user_id=principal.user_id,
    )
    return ProfileExtractionResponse(resume_id=resume_id, parsing_mode=_parsing_mode(request))


@router.get(
    "/{resume_id}/versions",
    response_model=list[ResumeHistoryItemResponse],
    summary="Owned resume lineage and immutable tailoring records",
)
async def list_versions(
    resume_id: UUID,
    request: Request,
    *,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
) -> Any:
    async with uow:
        items = await read_resume_history(
            uow=uow,
            storage=storage,
            candidate_id=principal.candidate_id,
            resume_id=ResumeId(str(resume_id)),
        )
    if items is None:
        return _not_found(request, ResumeNotFoundError.for_resume(ResumeId(str(resume_id))).message)
    return [ResumeHistoryItemResponse.model_validate(item) for item in items]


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


# --- reading, replacing and deleting the stored document ----------------------
#
# The three surface operations the Resumes page performs on a resume the
# candidate already owns. All three are scoped by construction: the id comes
# from the path, the candidate comes from the principal, and the two never
# meet until the `WHERE` clause.


@router.get(
    "/{resume_id}/file",
    summary="Read the stored document",
    responses={status.HTTP_404_NOT_FOUND: {"description": "No such resume"}},
)
async def get_resume_file(
    *,
    request: Request,
    resume_id: str,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
) -> Response:
    """The bytes the candidate uploaded, straight out of storage.

    Not the rendered PDF: this is the file the candidate's own browser
    put there, which is the only thing that proves what is actually
    stored. `Content-Disposition: inline` is what lets the UI preview
    it in a tab rather than downloading it.

    The lookup is scoped to the principal's candidate, so another
    candidate's id is the same 404 as an id that was never issued: a
    403 that distinguished them would confirm the id exists. The bytes
    themselves go nowhere else - never a log line, never a problem body -
    because a CV is the candidate's own document and a refusal says
    which resume was asked for, nothing about what is inside it.

    The media type is the parser's own allow-list, never the stored
    string. A `.txt` upload is accepted whatever Content-Type the browser
    declared, so the stored value is the candidate's word, not a fact
    about the bytes; serving it back under `inline` would let that word
    turn a text file into markup on this origin. `nosniff` keeps the
    browser from second-guessing the answer.

    The bytes are read once the unit of work has closed. A read and a
    decrypt of the largest CV the cap allows is slow work to hold a
    pooled connection and an open transaction for, and nothing about it
    needs that transaction.
    """
    async with uow:
        document = await uow.repositories.resumes.get(
            ResumeId(resume_id), candidate_id=principal.candidate_id
        )
        if document is None:
            # The same sentence the use cases raise, from the same place:
            # this route answers 404 with what they raise it with.
            return _not_found(request, ResumeNotFoundError.for_resume(ResumeId(resume_id)).message)
        storage_object_id = document.storage_object_id
        content_type = document.content_type
        filename = document.filename
    data = await storage.get(storage_object_id, owner=principal.candidate_id)
    return Response(
        content=data,
        media_type=_served_media_type(content_type),
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put(
    "/{resume_id}",
    response_model=ReplaceResponse,
    summary="Replace the file behind a resume",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such resume"},
        status.HTTP_409_CONFLICT: {"description": "Something still depends on this resume"},
        status.HTTP_413_CONTENT_TOO_LARGE: {"description": "File too large"},
    },
)
async def replace_resume_document(
    *,
    request: Request,
    resume_id: str,
    file: UploadFileField,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
    parser: Any = Depends_parser,
) -> ReplaceResponse | JSONResponse:
    """Replace the stored file behind a resume, keeping its identity.

    The row keeps its id, label, kind and parent - a variant still points
    at the resume it was derived from - and only the file-derived fields
    are refreshed. The size cap comes first for the same reason it does
    on upload: an oversize file is refused before anything is parsed,
    stored or read back.

    Two refusals are conflicts rather than bad requests, because they
    would succeed once the candidate clears the way: a version made from
    this resume quotes the bytes being replaced (`resume_has_versions`),
    and another resume already stores these bytes
    (`resume_duplicate_bytes`). Both carry the ids in `details`, which
    are safe to send - they are ids, never file contents.

    The extraction is re-enqueued because the profile was built from the
    old bytes and must be rebuilt from the new ones. A broker that
    refuses the publish is logged, not raised, exactly as on upload: the
    replacement is stored either way.
    """
    data = await file.read()
    if len(data) > _max_upload_bytes(request):
        # Refused before the read-back or the use case, and with the same
        # body the upload cap answers: two caps that phrased differently
        # would tell the candidate they had two different limits.
        return _too_large(request, len(data))
    async with uow:
        try:
            result = await replace_resume(
                uow=uow,
                storage=storage,
                parser=parser,
                candidate_id=principal.candidate_id,
                resume_id=ResumeId(resume_id),
                filename=file.filename or "",
                content_type=file.content_type or "",
                data=data,
            )
        except ResumeNotFoundError as exc:
            # Answered here rather than by a read before the use case: the
            # row is loaded once, by the code that needs it.
            return _not_found(request, exc.message)
        except ResumeConflictError as exc:
            return _conflict(request, exc)
    _enqueue_extraction(
        request=request,
        candidate_id=str(principal.candidate_id),
        resume_id=resume_id,
        user_id=principal.user_id,
    )
    summary = _summary(result.document)
    return ReplaceResponse(
        **summary.model_dump(),
        warnings=list(result.warnings),
        already_stored=result.already_stored,
    )


@router.delete(
    "/{resume_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    summary="Delete a resume",
    responses={
        status.HTTP_404_NOT_FOUND: {"description": "No such resume"},
        status.HTTP_409_CONFLICT: {"description": "Something still depends on this resume"},
    },
)
async def delete_resume_document(
    *,
    request: Request,
    resume_id: str,
    principal: Any = Depends_principal,
    uow: UnitOfWork = Depends_uow,
    storage: Storage = Depends_storage,
) -> Any:
    """Delete a resume, and the bytes nothing else references.

    A resume with derivations is refused until those are gone: a
    variant's text is grounded in its parent, and silently keeping a
    child after its parent would present claims the candidate can no
    longer see the source of. That refusal is a conflict, not a bad
    request - the delete would succeed the moment the versions are
    removed.

    The stored object may survive the row. A variant shares the
    original's object rather than copying it, so the bytes are only
    freed once the last resume that references them is gone; the same
    accounting is what keeps a variant's blob on disk when the variant
    is deleted.

    The profile and the career facts are deliberately left alone.
    `career_facts.resume_id` is `ON DELETE SET NULL` and the profile
    keeps the resume it was extracted from, so a deleted CV does not
    silently rewrite the history behind an answer.
    """
    async with uow:
        try:
            await delete_resume(
                uow=uow,
                storage=storage,
                candidate_id=principal.candidate_id,
                resume_id=ResumeId(resume_id),
            )
        except ResumeNotFoundError as exc:
            # The row is read by the use case that needs it, so a 404 does
            # not cost a second read of the widest row in the table.
            return _not_found(request, exc.message)
        except ResumeConflictError as exc:
            return _conflict(request, exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
        extraction_error=document.extraction_error,
        extraction_failed_at=document.extraction_failed_at,
    )


def _served_media_type(stored: str | None) -> str:
    """The media type the stored bytes may be served as.

    The stored value is whatever Content-Type the uploading browser
    declared, and a text upload is accepted whatever it declared, so it
    describes the client's claim rather than the document. Only the types
    a parser can actually produce are allowed to reach the response;
    anything else - a `.txt` declared `text/html`, a type the parser has
    never heard of - is answered as opaque bytes so the browser renders
    it or downloads it instead of interpreting it.
    """
    declared = (stored or "").split(";", 1)[0].strip().lower()
    if declared in SUPPORTED_CONTENT_TYPES:
        return declared
    return "application/octet-stream"


def _not_found(request: Request, detail: str) -> JSONResponse:
    """A 404 problem body. `detail` comes from `ResumeNotFoundError.for_resume`,
    so it never
    distinguishes an unknown id from somebody else's - which is the
    reason the sentence is written once and shared, rather than
    restated per route."""
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content=problem(
            status_code=status.HTTP_404_NOT_FOUND,
            title="Not found",
            detail=detail,
            code="resume_not_found",
            trace_id=trace_id_of(request),
        ),
        media_type=PROBLEM_TYPE,
    )


def _conflict(request: Request, exc: ResumeConflictError) -> JSONResponse:
    """A 409 for a refusal that is about what depends on the resume.

    The request was well-formed and would succeed once the candidate
    removes the dependency, which is why it is a 409 rather than the 422
    a plain `PermanentError` maps to - the file was never the problem.
    The use case's own sentence is the detail, and `exc.details` carries
    only ids and counts: which resume was refused and how many versions
    stand in the way.
    """
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content=problem(
            status_code=status.HTTP_409_CONFLICT,
            title="Conflict",
            detail=exc.message,
            code=exc.code,
            trace_id=trace_id_of(request),
            extra=exc.details,
        ),
        media_type=PROBLEM_TYPE,
    )


def _max_upload_bytes(request: Request) -> Any:
    """The configured upload cap, in bytes."""
    return request.app.state.settings.storage.max_upload_mb * 1024 * 1024


def _too_large(request: Request, size_bytes: int) -> JSONResponse:
    """The oversize refusal, shared by the upload and replace caps.

    One body for both verbs so the limit a candidate is told about can
    never drift between the upload that created the resume and the
    replacement that swaps its file.
    """
    max_bytes = _max_upload_bytes(request)
    # Refused before parsing or storage: an
    # oversize upload is a client error with a
    # precise, quotable body.
    return JSONResponse(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        content=problem(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            title="File too large",
            detail=(f"the upload is {size_bytes} bytes, over the {max_bytes} byte cap"),
            code="upload_too_large",
            trace_id=trace_id_of(request),
            extra={
                "size_bytes": size_bytes,
                "max_bytes": max_bytes,
            },
        ),
        media_type=PROBLEM_TYPE,
    )
