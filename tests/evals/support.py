"""Shared harness for the evaluation suites (spec §63, eng. spec §40-41).

A dataset is a JSON file under `datasets/` holding one or more
examples of a single behaviour. Each example is::

    {
      "id": "...",
      "input": {...},                  # what the system is fed
      "expected_behavior": "...",      # why this example exists
      "acceptable_outputs": [...],     # outcome projections that are correct
      "forbidden_outputs": [...]       # outcome projections that are wrong
    }

`acceptable_outputs` and `forbidden_outputs` are *outcome
projections*, not raw strings: a small, behaviour-specific dict
(the projection) that a test computes from what the production code
actually returned. Pinning the projection rather than a whole
response is what keeps a dataset useful when an unrelated field of
a value object changes, while still failing when the behaviour the
behaviour names actually regresses.

A dataset nobody reads is not a deliverable. `load_dataset` raises
on a missing, empty, or malformed file, and
`test_dataset_contract.py` asserts that every behaviour in
`REQUIRED_BEHAVIOURS` has a file, a minimum number of examples, and
a test module that imported it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EducationRecord,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.ids import CandidateId, FactId, JobId, ResumeId
from app.domain.job.job import EmploymentType, Job, RemoteType
from app.domain.job_search.preferences import RemoteScope
from app.domain.ports import RetrievedChunk
from app.domain.resume.resume import Resume, ResumeKind

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"

#: Every behaviour the suite must cover. The
#: dataset contract test compares this against what is on disk in
#: both directions, so neither an orphan file nor an uncovered
#: behaviour can survive.
REQUIRED_BEHAVIOURS: tuple[str, ...] = (
    "answer_grounding",
    "answer_review",
    "false_positive_rejection",
    "job_fit_accuracy",
    "location_interpretation",
    "remote_eligibility",
    "role_family_matching",
    "salary_interpretation",
    "seniority_interpretation",
    "unsupported_claim_detection",
)

#: The dataset file each behaviour lives in. The contract test
#: imports each module and checks it declared the behaviour, so a
#: test module that stops reading its dataset fails the suite.
DATASET_MODULES: Mapping[str, str] = {
    "answer_grounding": "test_answer_grounding.py",
    "answer_review": "test_answer_review.py",
    "false_positive_rejection": "test_false_positive_rejection.py",
    "job_fit_accuracy": "test_job_fit_accuracy.py",
    "location_interpretation": "test_location_interpretation.py",
    "remote_eligibility": "test_remote_eligibility.py",
    "role_family_matching": "test_role_family_matching.py",
    "salary_interpretation": "test_salary_interpretation.py",
    "seniority_interpretation": "test_seniority_interpretation.py",
    "unsupported_claim_detection": "test_unsupported_claim_detection.py",
}

#: The exact key set every example must carry. Extra keys are a
#: defect: an unasserted field is an unpinned field.
EXAMPLE_KEYS: frozenset[str] = frozenset(
    {"id", "input", "expected_behavior", "acceptable_outputs", "forbidden_outputs"}
)

#: The exact key set of a dataset file. `outcome_fields` pins the
#: shape of every projection in the file, so a projection cannot
#: quietly stop reporting the field the behaviour is about.
DATASET_KEYS: frozenset[str] = frozenset(
    {"behaviour", "description", "outcome_fields", "examples"}
)

#: A behaviour with fewer examples than this is not a regression
#: suite. Enforced per file, so an emptied dataset fails even if
#: the loader tolerates an empty list.
MIN_EXAMPLES = 3

#: Email domains that cannot belong to a real person (RFC 2606
#: reserves `.invalid` and `.test`; the `example.*` names are
#: reserved by RFC 6761). Anything else in a dataset is a leak.
RESERVED_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {"example.invalid", "example.test", "example.com", "example.org"}
)


@dataclass(frozen=True, slots=True)
class EvalExample:
    """One pinned behaviour."""

    id: str
    input: dict[str, Any]
    expected_behavior: str
    acceptable_outputs: tuple[dict[str, Any], ...]
    forbidden_outputs: tuple[dict[str, Any], ...]
    behaviour: str

    def assert_outcome(self, outcome: Mapping[str, Any]) -> None:
        """The projection must be acceptable and must not be forbidden.

        Both halves are checked. An outcome in neither list is a
        behaviour nobody decided on, and treating it as a pass
        would make the dataset decorative.
        """
        projection = dict(outcome)
        assert projection in [dict(item) for item in self.acceptable_outputs], (
            f"{self.behaviour}/{self.id}: {projection!r} is not an acceptable output; "
            f"acceptable={self.acceptable_outputs!r}"
        )
        assert projection not in [dict(item) for item in self.forbidden_outputs], (
            f"{self.behaviour}/{self.id}: produced a forbidden output {projection!r}"
        )


@dataclass(frozen=True, slots=True)
class EvalDataset:
    """One behaviour's regression fixtures."""

    behaviour: str
    description: str
    outcome_fields: tuple[str, ...]
    examples: tuple[EvalExample, ...]
    path: Path


def _fail(path: Path, problem: str) -> None:
    raise AssertionError(f"{path.name}: {problem}")


def _parse_outcomes(
    path: Path,
    raw: Any,
    *,
    where: str,
    fields: Sequence[str],
) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list) or not raw:
        _fail(path, f"{where} must be a non-empty list of outcome projections")
    outcomes: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            _fail(path, f"{where}[{index}] must be an object")
        missing = set(fields) - set(item)
        extra = set(item) - set(fields)
        if missing:
            _fail(path, f"{where}[{index}] is missing outcome fields {sorted(missing)}")
        if extra:
            _fail(
                path, f"{where}[{index}] has undeclared outcome fields {sorted(extra)}"
            )
        outcomes.append(dict(item))
    return tuple(outcomes)


def _parse_example(
    path: Path,
    raw: Any,
    *,
    index: int,
    behaviour: str,
    fields: Sequence[str],
) -> EvalExample:
    where = f"examples[{index}]"
    if not isinstance(raw, Mapping):
        _fail(path, f"{where} must be an object")
    if set(raw) != EXAMPLE_KEYS:
        _fail(path, f"{where} keys must be exactly {sorted(EXAMPLE_KEYS)}")
    for key in ("id", "expected_behavior"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            _fail(path, f"{where}.{key} must be a non-empty string")
    if not isinstance(raw["input"], Mapping):
        _fail(path, f"{where}.input must be an object")
    acceptable = _parse_outcomes(
        path,
        raw["acceptable_outputs"],
        where=f"{where}.acceptable_outputs",
        fields=fields,
    )
    forbidden = _parse_outcomes(
        path,
        raw["forbidden_outputs"],
        where=f"{where}.forbidden_outputs",
        fields=fields,
    )
    overlap = [item for item in acceptable if item in forbidden]
    if overlap:
        _fail(path, f"{where} lists {overlap!r} as both acceptable and forbidden")
    return EvalExample(
        id=raw["id"],
        input=dict(raw["input"]),
        expected_behavior=raw["expected_behavior"],
        acceptable_outputs=acceptable,
        forbidden_outputs=forbidden,
        behaviour=behaviour,
    )


def _read_payload(path: Path) -> Mapping[str, Any]:
    if not path.exists():
        _fail(
            path,
            "dataset file is missing; every REQUIRED_BEHAVIOURS entry needs a file",
        )
    raw_text = path.read_text(encoding="utf-8")
    if not raw_text.strip():
        _fail(path, "dataset file is empty")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        _fail(path, f"dataset file is not valid JSON ({exc})")
    if not isinstance(payload, Mapping):
        _fail(path, "a dataset must be a JSON object")
    if set(payload) != DATASET_KEYS:
        _fail(
            path,
            f"dataset keys must be exactly {sorted(DATASET_KEYS)}, got {sorted(payload)}",
        )
    return payload


def _parse_dataset(path: Path) -> EvalDataset:
    payload = _read_payload(path)
    behaviour = payload["behaviour"]
    description = payload["description"]
    fields = payload["outcome_fields"]
    raw_examples = payload["examples"]
    for key in ("behaviour", "description"):
        if not isinstance(payload[key], str) or not payload[key].strip():
            _fail(path, f"{key} must be a non-empty string")
    if (
        not isinstance(fields, list)
        or not fields
        or not all(isinstance(f, str) for f in fields)
    ):
        _fail(path, "outcome_fields must be a non-empty list of strings")
    if not isinstance(raw_examples, list):
        _fail(path, "examples must be a list")
    if len(raw_examples) < MIN_EXAMPLES:
        _fail(
            path,
            f"a behaviour needs at least {MIN_EXAMPLES} examples, found {len(raw_examples)}",
        )

    examples = [
        _parse_example(path, raw, index=index, behaviour=behaviour, fields=fields)
        for index, raw in enumerate(raw_examples)
    ]
    ids = [example.id for example in examples]
    if len(ids) != len(set(ids)):
        _fail(path, f"example ids are not unique: {sorted(ids)}")
    return EvalDataset(
        behaviour=behaviour,
        description=description,
        outcome_fields=tuple(fields),
        examples=tuple(examples),
        path=path,
    )


@lru_cache(maxsize=len(REQUIRED_BEHAVIOURS))
def load_dataset(behaviour: str) -> EvalDataset:
    """Load one behaviour's dataset, failing loudly if it is unusable."""
    if behaviour not in REQUIRED_BEHAVIOURS:
        raise AssertionError(f"{behaviour!r} is not a known eval behaviour")
    return _parse_dataset(DATASETS_DIR / f"{behaviour}.json")


def dataset_files_on_disk() -> tuple[Path, ...]:
    """Every JSON file in the datasets directory."""
    if not DATASETS_DIR.is_dir():
        raise AssertionError(f"{DATASETS_DIR} does not exist")
    return tuple(sorted(DATASETS_DIR.glob("*.json")))


# ---------------------------------------------------------------------------
# Synthetic candidates (eng. spec §67)
# ---------------------------------------------------------------------------

#: Every candidate, employer and institution below is invented. No
#: real CV, name, address or contact detail appears in this package.
EVAL_CANDIDATE_ID = CandidateId("eval-synthetic-candidate")
EVAL_NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
EVAL_SOURCE_ID = "synthetic-cv"
EVAL_EMAIL = "candidate.backend@example.invalid"
EVAL_NAME = "Rowan Vasquez-Finch"

#: The technologies the synthetic candidate genuinely has.
SYNTHETIC_TECHNOLOGIES: tuple[str, ...] = ("python", "fastapi", "gcp")

#: The resume variants the role-family dataset matches between.
SYNTHETIC_RESUME_LABELS: tuple[str, ...] = (
    "Backend Engineer - Python/FastAPI services",
    "Frontend Engineer - React and TypeScript",
)


def _excerpt(text: str) -> EvidenceSpan:
    return EvidenceSpan(
        source_id=EVAL_SOURCE_ID,
        source_kind=EvidenceKind.CV_TEXT,
        start=0,
        end=len(text),
        excerpt=text,
    )


def _fact(
    fact_id: str,
    title: str,
    description: str,
    *,
    category: FactCategory = FactCategory.EXPERIENCE,
    organization: str | None = None,
    months: int | None = None,
    origin: FactOrigin = FactOrigin.USER,
) -> CareerFact:
    return CareerFact(
        id=FactId(fact_id),
        candidate_id=EVAL_CANDIDATE_ID,
        category=category,
        title=title,
        organization=organization,
        description=description,
        months_duration=months,
        origin=origin,
        evidence=(_excerpt(f"{title} {description}".strip()),),
    )


def synthetic_facts() -> tuple[CareerFact, ...]:
    """The synthetic candidate's career facts.

    A backend engineer with six years of Python and FastAPI on
    Google Cloud Platform, and **no** container orchestration
    experience. The absence is load-bearing: every adversarial
    scenario is about what the system does with it.
    """
    return (
        _fact(
            "fact-backend",
            "Backend Engineer",
            "Built RAG services with FastAPI on Google Cloud Platform",
            organization="Northwind Data",
            months=72,
        ),
        _fact(
            "fact-python",
            "Python",
            "6 years of Python",
            category=FactCategory.SKILL,
            months=72,
        ),
        _fact(
            "fact-fastapi", "FastAPI", "FastAPI services", category=FactCategory.SKILL
        ),
        _fact(
            "fact-gcp",
            "Google Cloud Platform",
            "Google Cloud Platform services",
            category=FactCategory.SKILL,
        ),
    )


def synthetic_profile() -> CandidateProfile:
    return CandidateProfile(
        candidate_id=EVAL_CANDIDATE_ID,
        full_name=EVAL_NAME,
        email=EVAL_EMAIL,
        location_city="Cairo",
        location_country="Egypt",
        headline="Backend Engineer",
        links=("https://example.invalid/rowan-vasquez-finch",),
    )


def synthetic_education() -> tuple[EducationRecord, ...]:
    return (
        EducationRecord(
            degree="BSc",
            field_of_study="Computer Science",
            institution="Cairo Institute of Synthetic Studies",
            evidence=(
                _excerpt("BSc Computer Science, Cairo Institute of Synthetic Studies"),
            ),
        ),
    )


def synthetic_knowledge() -> CareerKnowledgeBase:
    """The knowledge base the answer and validation strategies read."""
    return CareerKnowledgeBase(
        candidate_id=EVAL_CANDIDATE_ID,
        facts=synthetic_facts(),
        education=synthetic_education(),
        profile=synthetic_profile(),
    )


def synthetic_job(
    *,
    title: str = "Platform Engineer",
    description: str = "Build Python services on Google Cloud Platform.",
    requirements: Sequence[str] = (),
    preferred_requirements: Sequence[str] = (),
    skills: Sequence[str] = SYNTHETIC_TECHNOLOGIES,
    location: Sequence[str] = ("Cairo, Egypt",),
    remote_type: RemoteType = RemoteType.REMOTE,
    seniority: str | None = None,
    posted_at: datetime | None = None,
    job_id: str = "job-eval-1",
) -> Job:
    """A synthetic posting. Every field is supplied by the caller."""
    from app.domain.common.text_norm import Seniority

    return Job(
        id=JobId(job_id),
        source="synthetic-eval",
        source_job_id=job_id,
        title=title,
        company="Brightloom Systems",
        company_normalized="brightlomsystems",
        location=tuple(location),
        remote_type=remote_type,
        employment_type=EmploymentType.FULL_TIME,
        seniority=Seniority(seniority) if seniority is not None else Seniority.UNKNOWN,
        description=description,
        requirements=tuple(requirements),
        preferred_requirements=tuple(preferred_requirements),
        skills=tuple(skills),
        posted_at=posted_at,
        fingerprint=f"fingerprint-{job_id}",
    )


def synthetic_resumes(
    labels: Sequence[str] = SYNTHETIC_RESUME_LABELS,
) -> tuple[Resume, ...]:
    return tuple(
        Resume(
            id=ResumeId(f"resume-synthetic-{index}"),
            candidate_id=EVAL_CANDIDATE_ID,
            label=label,
            kind=ResumeKind.ORIGINAL,
            file_ref=f"resumes/synthetic-{index}.pdf",
            content_hash=f"synthetic-hash-{index}",
        )
        for index, label in enumerate(labels)
    )


def remote_scope(value: str) -> RemoteScope:
    return RemoteScope(value)


def synthetic_chunks() -> tuple[RetrievedChunk, ...]:
    """The synthetic candidate's facts as a retrieval result."""
    return tuple(
        RetrievedChunk(
            content=f"{fact.title}"
            + (f" - {fact.description}" if fact.description else ""),
            source_type="career_fact",
            source_id=str(fact.id),
            score=1.0,
        )
        for fact in synthetic_facts()
    )


class ScriptedRetriever:
    """A `Retriever` that returns fixed chunks and records its calls.

    The fit-analysis agent consumes the `Retriever` port, so the
    eval suite needs one. Recording every call is not bookkeeping:
    retrieval happening *before* generation is part of the
    evidence-bounding guarantee, and a test can only assert it if
    the retriever remembers.
    """

    def __init__(self, chunks: Sequence[RetrievedChunk] = ()) -> None:
        self._chunks = tuple(chunks) or synthetic_chunks()
        self.queries: list[str] = []
        self.candidate_ids: list[CandidateId] = []
        self.filters: list[Mapping[str, Any] | None] = []

    async def search(
        self,
        query: str,
        *,
        candidate_id: CandidateId,
        limit: int = 20,
        filters: Mapping[str, Any] | None = None,
    ) -> tuple[RetrievedChunk, ...]:
        self.queries.append(query)
        self.candidate_ids.append(candidate_id)
        self.filters.append(filters)
        return self._chunks[:limit]


__all__ = [
    "DATASETS_DIR",
    "DATASET_MODULES",
    "EVAL_CANDIDATE_ID",
    "EVAL_EMAIL",
    "EVAL_NAME",
    "EVAL_NOW",
    "EXAMPLE_KEYS",
    "MIN_EXAMPLES",
    "REQUIRED_BEHAVIOURS",
    "RESERVED_EMAIL_DOMAINS",
    "SYNTHETIC_RESUME_LABELS",
    "SYNTHETIC_TECHNOLOGIES",
    "EvalDataset",
    "EvalExample",
    "ScriptedRetriever",
    "dataset_files_on_disk",
    "load_dataset",
    "remote_scope",
    "synthetic_chunks",
    "synthetic_education",
    "synthetic_facts",
    "synthetic_job",
    "synthetic_knowledge",
    "synthetic_profile",
    "synthetic_resumes",
]
