"""Use cases for CV ingestion and profile construction.

Three commands, in the order a candidate performs them:

1. `upload_resume` - parse, store encrypted, dedupe by content hash.
2. `extract_profile` - run the extraction agent, verify every claim, persist.
3. `rebuild_knowledge_base` - embed facts and assemble the retrieval surface.

Each takes a `UnitOfWork`, so a failure part-way through cannot leave a profile
without its facts.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from app.agents.extract_profile import ExtractProfileAgent, ValidationReport
from app.application.connections.effective import require_service
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    ResumeDocument,
)
from app.domain.common.errors import NeedsUserActionError, PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.connections.capability import ServiceType
from app.domain.ports import DocumentParser, EmbeddingProvider, LLMProvider, Storage, UnitOfWork

CV_TEXT_PLACEHOLDER = "<cv_text>"


def require_a_supported_cv(filename: str, content_type: str | None, parser: DocumentParser) -> None:
    """Refuse a file the parsers cannot read, before anything is written.

    Upload and replacement are the same question about the same file:
    will something be able to read text out of it. The answer is the
    parser's, and it is asked in one place so the two paths cannot
    disagree - a candidate who is told a format is acceptable on one
    screen and rejected on the other was told something false by one
    of them.

    A rename is still a rename: a `.exe` named `cv.pdf` fails on the
    magic bytes inside `parse`, not here, because a name is metadata
    and the bytes are the document.
    """
    if not filename or not filename.strip():
        raise PermanentError("a filename is required")
    if not parser.supports(filename, content_type):
        raise PermanentError(
            f"unsupported CV format: {filename}. Upload a PDF, DOCX or TXT.",
            details={"filename": filename, "content_type": content_type},
        )


@dataclass(frozen=True, slots=True)
class UploadResumeResult:
    document: ResumeDocument
    #: True when the same bytes were already stored, so nothing was duplicated.
    already_stored: bool
    warnings: tuple[str, ...] = ()


async def upload_resume(
    *,
    uow: UnitOfWork,
    storage: Storage,
    parser: DocumentParser,
    candidate_id: CandidateId,
    filename: str,
    content_type: str | None,
    data: bytes,
) -> UploadResumeResult:
    """Parse and store a CV.

    The uploaded filename is metadata only; the stored object id is derived from
    the content hash, so re-uploading the same CV is a no-op rather than a
    duplicate. An unsupported extension or a bad magic number fails here, before
    anything is written.
    """
    require_a_supported_cv(filename, content_type, parser)

    content_hash = hashlib.sha256(data).hexdigest()
    existing = await uow.repositories.resumes.get_by_hash(content_hash, candidate_id=candidate_id)
    if existing is not None:
        return UploadResumeResult(document=existing, already_stored=True)

    await require_service(uow, str(candidate_id), ServiceType.CV_PARSER)
    parsed = await parser.parse(data, filename=filename)
    warnings = tuple(str(w) for w in (parsed.metadata or {}).get("warnings", ()))

    if parsed.is_scanned:
        # Stored anyway, so the candidate can see what was uploaded, but the
        # caller is told plainly that nothing can be extracted from it.
        warnings = (*warnings, "no text layer detected; OCR is not applied")

    stored = await storage.put(
        data,
        content_type=content_type or "application/octet-stream",
        owner=candidate_id,
        prefix="resume",
    )

    import uuid

    document = ResumeDocument(
        id=ResumeId(str(uuid.uuid4())),
        candidate_id=candidate_id,
        # A filename is user-controlled text that may later appear in a prompt
        # or a screenshot; store only its stem.
        filename=_safe_filename(filename),
        content_type=content_type or "application/octet-stream",
        content_hash=content_hash,
        storage_object_id=stored.object_id,
        size_bytes=stored.size_bytes,
        text=parsed.text,
        is_scanned=parsed.is_scanned,
        page_count=parsed.page_count,
        uploaded_at=datetime.now(UTC),
    )
    await uow.repositories.resumes.add(document)
    await uow.commit()
    return UploadResumeResult(document=document, already_stored=False, warnings=warnings)


@dataclass(frozen=True, slots=True)
class ExtractProfileResult:
    profile: CandidateProfile
    facts: tuple[CareerFact, ...]
    report: ValidationReport


async def extract_profile(
    *,
    uow: UnitOfWork,
    llm: LLMProvider,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    user_id: str | None = None,
    id_factory: object | None = None,
) -> ExtractProfileResult:
    """Extract a profile and verified facts from a stored CV.

    `user_id` is the accounts-mode principal's account id. It is written to the
    profile row as its owner, so a profile belongs to the account that
    extracted it and `local_single_user` runs - which have no account - leave
    the column `NULL` by passing nothing.
    """
    resume = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
    if resume is None:
        raise PermanentError(
            f"no resume {resume_id!r} for this candidate", details={"resume_id": str(resume_id)}
        )
    if resume.is_scanned:
        raise NeedsUserActionError(
            "this CV has no text layer",
            prompt="Upload a text-based PDF or DOCX so the profile can be grounded in it.",
        )

    agent = ExtractProfileAgent(llm, candidate_id=candidate_id, id_factory=id_factory)
    extraction, report = await agent.run(
        resume_id=resume_id, cv_text=resume.text, is_scanned=resume.is_scanned
    )

    # Replace, never accumulate: re-extracting the same CV must not double the
    # fact list.
    await uow.repositories.career_facts.delete_for_resume(
        candidate_id=candidate_id, resume_id=resume_id
    )
    await uow.repositories.candidate_profiles.upsert(extraction.profile)
    # A success clears the failure the previous run recorded on the
    # resume, in the same transaction as the facts it produced: the
    # record must never say the last run failed when it did not.
    await uow.repositories.resumes.record_extraction_error(
        resume_id,
        candidate_id=candidate_id,
        error=None,
        failed_at=None,
    )
    if user_id is not None:
        # The accounts store writes the owner link: the profile's identity is
        # its `candidate_id`, and the account that created it lives on the row
        # rather than in the domain aggregate.
        await uow.repositories.users.link_profile(candidate_id=str(candidate_id), user_id=user_id)
    await uow.repositories.career_facts.add_many(list(extraction.facts))
    await uow.commit()
    return ExtractProfileResult(
        profile=extraction.profile,
        facts=tuple(extraction.facts),
        report=report,
    )


@dataclass(frozen=True, slots=True)
class KnowledgeBaseResult:
    knowledge_base: CareerKnowledgeBase
    embedded: int


async def rebuild_knowledge_base(
    *,
    uow: UnitOfWork,
    embeddings: EmbeddingProvider,
    candidate_id: CandidateId,
) -> KnowledgeBaseResult:
    """Assemble the retrieval surface for the answer engine.

    Embeddings are computed per fact so retrieval is per-fact, which is what
    makes a citation addressable. The whole CV is never embedded as one blob.
    """
    profile = await uow.repositories.candidate_profiles.get(candidate_id)
    facts = list(await uow.repositories.career_facts.list_for_candidate(candidate_id=candidate_id))
    if not facts:
        raise PermanentError(
            "no career facts yet; extract a profile first",
            details={"candidate_id": str(candidate_id)},
        )

    embedded = 0
    if facts:
        texts = [_embedding_text(fact) for fact in facts]
        vectors = await embeddings.embed_documents(texts)
        if len(vectors) != len(facts):
            raise PermanentError(
                f"embedding provider returned {len(vectors)} vectors for {len(facts)} facts"
            )
        embedded = len(vectors)

    knowledge_base = CareerKnowledgeBase(
        candidate_id=candidate_id, facts=tuple(facts), profile=profile
    )
    await uow.commit()
    return KnowledgeBaseResult(knowledge_base=knowledge_base, embedded=embedded)


def _embedding_text(fact: CareerFact) -> str:
    parts = [fact.title]
    if fact.organization:
        parts.append(fact.organization)
    if fact.description:
        parts.append(fact.description)
    return " | ".join(parts)


def _safe_filename(filename: str) -> str:
    from pathlib import PurePath

    stem = PurePath(filename.strip().replace("\\", "/")).name
    # Keep the extension so the UI can label it; drop everything else odd.
    cleaned = "".join(ch for ch in stem if ch.isalnum() or ch in "._- ")
    return cleaned.strip()[:120] or "resume"


__all__ = [
    "ExtractProfileResult",
    "KnowledgeBaseResult",
    "UploadResumeResult",
    "extract_profile",
    "rebuild_knowledge_base",
    "upload_resume",
]
