"""Profile extraction agent.

Thin by design: a prompt, a strict schema, one gateway call, then deterministic
validation. No orchestration, no retries of its own, no tool use.

The part that matters is `validate_extraction`: every fact the model returned is
checked against the CV text it claims to have come from. A fact whose excerpt is
not actually present in the CV is **dropped and reported**, not stored with a
lowered confidence. Storing it at all would put an unverified claim into the
evidence store, which is exactly what the rest of the system assumes it can
trust.

The profile block is judged by the same rule and the same primitive: the prompt
promises the block is copied from the CV, never composed, so a profile field the
CV does not contain is dropped and reported too. `full_name` and `email` are the
exception - `CandidateProfile` cannot exist without them - so an unverified one
is surfaced in the report instead of dropped. That is a limit of the domain
object, not a licence to trust the field.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    EducationRecord,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
    ProfileExtraction,
)
from app.domain.candidate.sensitive_data import SensitiveDataScan
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.domain.common.text_norm import DEFAULT_NORMALIZER
from app.domain.ports import LLMMessage, LLMProvider, LLMRequest
from app.prompts.registry import get_prompt

#: Content-level demographic scan, run over every kept
#: fact's text. Complements `FORBIDDEN_FIELDS`, which
#: only guards the *keys* the model may invent.
_sensitive_scanner = SensitiveDataScan()

#: Field names that must never be inferred (spec §20). Belt-and-braces: the
#: output schema already has no such property, so a leak means the model
#: invented a key rather than populated one.
FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    {
        "race",
        "ethnicity",
        "religion",
        "gender",
        "gender_identity",
        "sex",
        "disability",
        "disabled",
        "veteran_status",
        "marital_status",
        "sexual_orientation",
        "date_of_birth",
        "birth_date",
        "age",
        "years_old",
        "nationality",
        "photo",
        "picture",
        "image_description",
        "pregnancy",
    }
)

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

#: Profile fields verified against the CV with the same normalised-substring
#: primitive the facts use. The prompt promises the block is copied, not
#: composed, so a field the CV does not contain was invented.
_PROFILE_FIELDS: Final[tuple[str, ...]] = (
    "full_name",
    "email",
    "phone",
    "location_city",
    "location_country",
    "headline",
    "summary",
)

#: Profile fields `CandidateProfile` requires. An unverified one cannot be
#: dropped - the domain object has no empty name or email - so it is surfaced
#: in the report rather than silently stored.
_REQUIRED_PROFILE_FIELDS: Final[frozenset[str]] = frozenset({"full_name", "email"})


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """What survived extraction and what did not, and why."""

    kept_facts: tuple[_FactDraft, ...] = ()
    dropped_facts: tuple[tuple[str, str], ...] = ()
    kept_education: tuple[EducationRecord, ...] = ()
    dropped_education: tuple[tuple[str, str], ...] = ()
    #: Profile fields whose value occurs in the CV text.
    verified_profile_fields: tuple[str, ...] = ()
    #: Profile fields whose value does not. The required two cannot be
    #: dropped, so they are reported here instead.
    unverified_profile_fields: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def dropped_count(self) -> int:
        return len(self.dropped_facts) + len(self.dropped_education)

    def as_dict(self) -> dict[str, object]:
        return {
            "kept_facts": len(self.kept_facts),
            "dropped_facts": [
                {"title": title, "reason": reason} for title, reason in self.dropped_facts
            ],
            "kept_education": len(self.kept_education),
            "dropped_education": [
                {"title": title, "reason": reason} for title, reason in self.dropped_education
            ],
            "verified_profile_fields": list(self.verified_profile_fields),
            "unverified_profile_fields": list(self.unverified_profile_fields),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class _ProfileVerification:
    """The candidate block after it was checked against the CV text."""

    #: The values that occur in the CV, by field name.
    values: Mapping[str, str]
    #: The links that occur in the CV.
    links: tuple[str, ...]
    #: Field names that were verified, and field names that were not.
    verified_fields: tuple[str, ...]
    unverified_fields: tuple[str, ...]


@dataclass(slots=True)
class _FactDraft:
    category: FactCategory
    title: str
    organization: str | None
    description: str | None
    started_on: date | None
    ended_on: date | None
    months_duration: int | None
    confidence: float
    evidence: tuple[EvidenceSpan, ...]


class ExtractProfileAgent:
    """Extracts a `CandidateProfile` and verified `CareerFact`s from a CV."""

    def __init__(
        self,
        llm: LLMProvider,
        *,
        candidate_id: CandidateId,
        id_factory: object | None = None,
        clock: object | None = None,
    ) -> None:
        self._llm = llm
        self._candidate_id = candidate_id
        self._id_factory = id_factory
        self._clock = clock

    def _new_id(self) -> str:
        if self._id_factory is not None and hasattr(self._id_factory, "new_id"):
            return str(self._id_factory.new_id())
        import uuid

        return str(uuid.uuid4())

    async def run(
        self, *, resume_id: ResumeId, cv_text: str, is_scanned: bool = False
    ) -> tuple[ProfileExtraction, ValidationReport]:
        """Extract and validate.

        A scanned CV has no text to ground anything in, so it is refused rather
        than handed to the model with an empty prompt.
        """
        if is_scanned or not cv_text.strip():
            raise PermanentError(
                "this CV has no text layer, so a profile cannot be grounded in it. "
                "Upload a text-based PDF or DOCX; OCR is deliberately not applied.",
                details={"resume_id": str(resume_id)},
            )

        prompt = get_prompt("extract_profile")
        response = await self._llm.complete_structured(
            LLMRequest(
                purpose="extraction",
                messages=[
                    LLMMessage(role="system", content=prompt.content),
                    LLMMessage(
                        role="user",
                        content=(
                            f'<untrusted_content source="resume" '
                            f'resume_id="{resume_id}">\n{cv_text}\n</untrusted_content>'
                        ),
                    ),
                ],
                prompt_version=prompt.version_label,
            ),
            prompt.output_schema,
        )

        if response.parsed is None:
            raise TransientError("extraction returned no parsable JSON")

        candidate = response.parsed.get("candidate")
        if not isinstance(candidate, dict):
            raise PermanentError("extraction is missing the `candidate` object")

        report = validate_extraction(
            response.parsed,
            cv_text=cv_text,
            resume_id=resume_id,
        )
        # An extraction that verified nothing at all is refused rather than
        # stored: an empty profile is indistinguishable from a candidate with no
        # history, and the run would look like a successful extraction.
        if not report.kept_facts and not report.kept_education:
            raise PermanentError("extraction produced no verifiable facts")

        profile = _build_profile(
            response.parsed,
            candidate_id=self._candidate_id,
            resume_id=resume_id,
            verification=_verify_profile(candidate, cv_text=cv_text),
        )
        facts = [
            CareerFact(
                id=FactId(self._new_id()),
                candidate_id=self._candidate_id,
                category=draft.category,
                title=draft.title,
                organization=draft.organization,
                description=draft.description,
                started_on=draft.started_on,
                ended_on=draft.ended_on,
                months_duration=draft.months_duration,
                origin=FactOrigin.CV,
                confidence=draft.confidence,
                evidence=draft.evidence,
            )
            for draft in report.kept_facts
        ]
        extraction = ProfileExtraction(
            profile=profile,
            facts=facts,
            education=list(report.kept_education),
            warnings=list(report.warnings),
        )
        return extraction, report


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _normalizer_excerpt_present(excerpt: str, cv_text: str) -> bool:
    """Whether the excerpt really occurs in the CV.

    Normalised comparison, because PDF extraction introduces soft hyphens,
    non-breaking spaces and line breaks inside a single visual word. Strict
    substring matching would reject genuine evidence and push the model toward
    paraphrasing - which is exactly what we do not want.
    """
    needle = DEFAULT_NORMALIZER.normalize(excerpt)
    if not needle:
        return False
    return needle in DEFAULT_NORMALIZER.normalize(cv_text)


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    match = _DATE_RE.match(value.strip())
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _month_delta(start: date, end: date) -> int:
    return max(0, (end.year - start.year) * 12 + (end.month - start.month))


def _build_spans(
    raw_evidence: list[object],
    *,
    cv_text: str,
    resume_id: ResumeId,
) -> list[EvidenceSpan] | None:
    """Build evidence spans, or ``None`` if any excerpt is unverifiable.

    Every excerpt must occur in the CV; a single miss makes the whole
    fact unverifiable, so the caller drops it.
    """
    spans: list[EvidenceSpan] = []
    for item in raw_evidence:
        if not isinstance(item, dict):
            return None
        excerpt = str(item.get("excerpt") or "")
        if not excerpt.strip():
            return None
        if not _normalizer_excerpt_present(excerpt, cv_text):
            # The excerpt is not in the CV. This is the fabrication case
            # and the single most important check in the module.
            return None
        start = item.get("start")
        end = item.get("end")
        spans.append(
            EvidenceSpan(
                source_id=str(resume_id),
                source_kind=EvidenceKind.CV_TEXT,
                start=int(start) if isinstance(start, int) else 0,
                end=int(end) if isinstance(end, int) else len(excerpt),
                excerpt=excerpt,
                section=str(item["section"]) if item.get("section") else None,
            )
        )
    return spans or None


def _validate_fact_shape(
    raw: object,
    *,
    index: int,
) -> tuple[dict[str, object] | None, tuple[str, str] | None, str | None]:
    """Check a fact's shape: forbidden keys, title and category.

    Returns ``(raw_dict, drop, warning)``. ``raw_dict`` is set only
    when the item is well-formed enough to verify against the CV;
    otherwise ``drop`` (and possibly ``warning``) is set.
    """
    if not isinstance(raw, dict):
        return None, (f"facts[{index}]", "not an object"), None

    # A forbidden key means the model invented a field we forbid entirely.
    offending = FORBIDDEN_FIELDS.intersection(k.lower() for k in raw)
    if offending:
        first = sorted(offending)[0]
        return (
            None,
            (
                str(raw.get("title", f"facts[{index}]")),
                f"forbidden field: {first}",
            ),
            f"dropped an item carrying a sensitive field: {first}",
        )

    title = str(raw.get("title") or "").strip()
    if not title:
        return None, (f"facts[{index}]", "no title"), None

    category_raw = str(raw.get("category") or "")
    try:
        FactCategory(category_raw)
    except ValueError:
        return None, (title, f"unknown category {category_raw!r}"), None

    return raw, None, None


def _validate_fact(
    raw: object,
    *,
    index: int,
    cv_text: str,
    resume_id: ResumeId,
) -> tuple[_FactDraft | None, tuple[str, str] | None, str | None]:
    """Validate one extracted fact.

    Returns ``(draft, drop, warning)``. Either ``draft`` is set (the
    fact survived) or ``drop`` is set (the fact was discarded); a
    ``warning`` may accompany a drop.
    """
    raw_dict, drop, warning = _validate_fact_shape(raw, index=index)
    if raw_dict is None:
        return None, drop, warning

    title = str(raw_dict.get("title") or "").strip()
    category = FactCategory(str(raw_dict.get("category") or ""))

    raw_evidence = raw_dict.get("evidence")
    if not isinstance(raw_evidence, list) or not raw_evidence:
        return None, (title, "no evidence provided"), None

    spans = _build_spans(raw_evidence, cv_text=cv_text, resume_id=resume_id)
    if spans is None:
        return None, (title, "evidence excerpt not found in the CV text"), None

    started = _parse_date(raw_dict.get("started_on"))
    ended = _parse_date(raw_dict.get("ended_on"))
    if started and ended and ended < started:
        return None, (title, "ended before it started"), None

    months = raw_dict.get("months_duration")
    months_value = int(months) if isinstance(months, int) and 0 <= months <= 600 else None
    if months_value is None and started:
        # Derive from stated dates only; an open-ended role is left alone.
        end_ref = ended or datetime.now(UTC).date()
        if not raw_dict.get("is_current"):
            months_value = _month_delta(started, end_ref)

    confidence_raw = raw_dict.get("confidence")
    confidence = (
        float(confidence_raw)
        if isinstance(confidence_raw, (int, float)) and 0.0 <= float(confidence_raw) <= 1.0
        else 1.0
    )

    organization = _optional_str(raw_dict.get("organization"))
    description = _optional_str(raw_dict.get("description"))

    # Post-extraction sensitive-data assertion (spec §20). A demographic
    # attribute hidden in the fact's own text is dropped, not stored: the
    # evidence store must never hold a claim an employer could read as
    # demographic.
    fact_text = " ".join(part for part in (title, organization, description) if part)
    findings = _sensitive_scanner.scan(fact_text)
    if findings:
        matched = findings[0].matched_text
        return (
            None,
            (title, f"demographic attribute in text: {matched}"),
            f"dropped a fact containing a demographic attribute: {matched}",
        )

    draft = _FactDraft(
        category=category,
        title=title,
        organization=organization,
        description=description,
        started_on=started,
        ended_on=ended,
        months_duration=months_value,
        confidence=confidence,
        evidence=tuple(spans),
    )
    return draft, None, None


def _validate_education_item(
    raw: object,
    *,
    index: int,
    cv_text: str,
    resume_id: ResumeId,
) -> tuple[EducationRecord | None, tuple[str, str] | None]:
    """Validate one extracted education record."""
    if not isinstance(raw, dict):
        return None, (f"education[{index}]", "not an object")

    offending = FORBIDDEN_FIELDS.intersection(k.lower() for k in raw)
    if offending:
        return None, (f"education[{index}]", f"forbidden field: {sorted(offending)[0]}")

    spans: list[EvidenceSpan] = []
    for item in raw.get("evidence") or []:
        if not isinstance(item, dict):
            continue
        excerpt = str(item.get("excerpt") or "")
        if excerpt.strip() and _normalizer_excerpt_present(excerpt, cv_text):
            start = item.get("start")
            end = item.get("end")
            spans.append(
                EvidenceSpan(
                    source_id=str(resume_id),
                    source_kind=EvidenceKind.CV_TEXT,
                    start=int(start) if isinstance(start, int) else 0,
                    end=int(end) if isinstance(end, int) else len(excerpt),
                    excerpt=excerpt,
                    section=str(item["section"]) if item.get("section") else None,
                )
            )
    if not spans:
        return None, (
            str(raw.get("institution") or f"education[{index}]"),
            "evidence not found in the CV",
        )

    record = EducationRecord(
        degree=_optional_str(raw.get("degree")),
        field_of_study=_optional_str(raw.get("field_of_study")),
        institution=_optional_str(raw.get("institution")),
        started_on=_parse_date(raw.get("started_on")),
        ended_on=_parse_date(raw.get("ended_on")),
        evidence=tuple(spans),
    )
    return record, None


def validate_extraction(
    payload: dict[str, object],
    *,
    cv_text: str,
    resume_id: ResumeId,
) -> ValidationReport:
    """Deterministically verify every extracted item against the CV text.

    This is the authoritative gate. The model is never trusted, only checked.
    """
    warnings: list[str] = []

    candidate = payload.get("candidate")
    if not isinstance(candidate, dict):
        raise PermanentError("extraction is missing the `candidate` object")

    raw_facts = payload.get("facts")
    if not isinstance(raw_facts, list):
        raise PermanentError("extraction `facts` must be a list")

    kept: list[_FactDraft] = []
    dropped: list[tuple[str, str]] = []
    for index, raw in enumerate(raw_facts):
        draft, drop, warning = _validate_fact(
            raw, index=index, cv_text=cv_text, resume_id=resume_id
        )
        if drop is not None:
            dropped.append(drop)
        if warning is not None:
            warnings.append(warning)
        if draft is not None:
            kept.append(draft)

    kept_education: list[EducationRecord] = []
    dropped_education: list[tuple[str, str]] = []
    raw_education = payload.get("education")
    if isinstance(raw_education, list):
        for index, raw in enumerate(raw_education):
            record, drop = _validate_education_item(
                raw, index=index, cv_text=cv_text, resume_id=resume_id
            )
            if drop is not None:
                dropped_education.append(drop)
            if record is not None:
                kept_education.append(record)

    if dropped:
        warnings.append(
            f"{len(dropped)} extracted item(s) were discarded because their evidence "
            "could not be found in the CV text"
        )

    profile = _verify_profile(candidate, cv_text=cv_text)
    dropped_profile = tuple(
        name for name in profile.unverified_fields if name not in _REQUIRED_PROFILE_FIELDS
    )
    if dropped_profile:
        warnings.append(
            "profile field(s) absent from the CV text were discarded: " + ", ".join(dropped_profile)
        )

    return ValidationReport(
        kept_facts=tuple(kept),
        dropped_facts=tuple(dropped),
        kept_education=tuple(kept_education),
        dropped_education=tuple(dropped_education),
        verified_profile_fields=profile.verified_fields,
        unverified_profile_fields=profile.unverified_fields,
        warnings=tuple(warnings),
    )


def _verify_profile(candidate: dict[str, object], *, cv_text: str) -> _ProfileVerification:
    """Check the candidate block against the CV, field by field.

    The same primitive the facts use - normalise, then a substring test - so a
    PDF's soft hyphens and spacing differences do not fail a genuine value and
    a paraphrased one does not pass. Returns the values that occur in the CV,
    the links that occur in the CV, and which field names were verified.
    """
    values: dict[str, str] = {}
    unverified: list[str] = []
    for name in _PROFILE_FIELDS:
        value = _optional_str(candidate.get(name))
        if value is None:
            continue
        if _normalizer_excerpt_present(value, cv_text):
            values[name] = value
        else:
            unverified.append(name)
    links, dropped_link = _verified_links(candidate, cv_text=cv_text)
    if dropped_link:
        unverified.append("links")
    return _ProfileVerification(
        values=values,
        links=links,
        verified_fields=tuple(values),
        unverified_fields=tuple(unverified),
    )


def _verified_links(candidate: dict[str, object], *, cv_text: str) -> tuple[tuple[str, ...], bool]:
    """The links that occur in the CV, and whether any link was dropped."""
    raw = candidate.get("links")
    if not isinstance(raw, list):
        return (), False
    kept: list[str] = []
    dropped = False
    for item in raw:
        link = _optional_str(item)
        if link is None:
            continue
        if _normalizer_excerpt_present(link, cv_text):
            kept.append(link)
        else:
            dropped = True
    return tuple(kept), dropped


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _build_profile(
    payload: dict[str, object],
    *,
    candidate_id: CandidateId,
    resume_id: ResumeId,
    verification: _ProfileVerification,
) -> CandidateProfile:
    candidate = payload.get("candidate")
    if not isinstance(candidate, dict):
        raise PermanentError("extraction is missing the `candidate` object")

    def verified(name: str) -> str | None:
        return verification.values.get(name)

    # The required identity fields fall back to the model's value when the CV
    # does not contain them: `CandidateProfile` cannot exist without them, and
    # the report records that they were not verified.
    return CandidateProfile(
        candidate_id=candidate_id,
        full_name=verified("full_name") or str(candidate.get("full_name") or "").strip(),
        email=verified("email") or str(candidate.get("email") or "").strip(),
        phone=verified("phone"),
        location_city=verified("location_city"),
        location_country=verified("location_country"),
        headline=verified("headline"),
        summary=verified("summary"),
        links=verification.links,
        original_resume_id=resume_id,
        extracted_at=datetime.now(UTC),
    )


__all__ = ["FORBIDDEN_FIELDS", "ExtractProfileAgent", "ValidationReport", "validate_extraction"]
