"""The fit-analysis agent (spec §15, §65).

The agent is the cascade's LLM stage. It retrieves the
candidate's relevant career facts — never the whole CV —
scores one posting against them, and maps the structured
response onto the domain `FitScore`.

Three properties are enforced here, not trusted:

* **Evidence-bounded context.** The prompt carries only
  the retrieved facts, the job context and the output
  schema. A fact that was not retrieved never reaches
  the model, so the model cannot ground a claim in it.
* **Unsupported claims are absent.** An evidence id that
  was never retrieved is a fabrication, and a strength no
  retrieved fact shares a token with is unsupported. Both
  are dropped from the fit signals, flagged in the
  explanations, and penalized in the confidence.
* **A schema violation triggers regeneration** on the
  same provider, never a provider fallback (eng.
  spec §22): a differently-shaped answer from another
  model would slip past the claim->evidence check.

The agent pins the prompt version it speaks, and a version
that asks for the five-dimension rubric must return it: an
answer that omits it, scores a dimension outside [1, 5] or
names a tier outside the closed set is a schema violation,
regenerated once and then refused rather than scored with
the dimensions quietly missing.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.job.job import Job
from app.domain.matching.fit_score import SCORING_DIMENSIONS, DimensionScore, FitScore
from app.domain.ports import (
    LLMMessage,
    LLMProvider,
    LLMPurpose,
    LLMRequest,
    LLMResponse,
    RetrievedChunk,
    Retriever,
)
from app.prompts.registry import get_prompt

#: How many career facts an analysis may ground itself in.
DEFAULT_EVIDENCE_LIMIT = 10

#: A schema violation is regenerated once on the same
#: provider before it is surfaced.
MAX_REGENERATIONS = 1

#: The prompt version that introduced the five-dimension
#: rubric. Pinned explicitly rather than loaded as the
#: registry default: a caller must choose the answer shape
#: it knows how to validate, and the registry's default is
#: whatever version file happens to be newest.
DIMENSION_PROMPT_VERSION = 2

#: Confidence deducted per unsupported claim.
UNSUPPORTED_CLAIM_PENALTY = 0.25


class DimensionSpec(BaseModel):
    """One dimension of the v2 rubric, strictly validated.

    Mirrors the `dimension_scores` item of
    `prompts/job_matching/schema.json`: the dimension is one of the
    five the rubric names, the score is an integer in [1, 5], the
    tier is one of the three evidence tiers, and nothing extra is
    accepted.
    """

    model_config = ConfigDict(extra="forbid")

    dimension: Literal[
        "cv_match",
        "target_alignment",
        "compensation",
        "cultural_signals",
        "red_flags",
    ]
    score: int = Field(ge=1, le=5)
    evidence_tier: Literal["supported", "partial", "unknown"]
    evidence: list[str]
    gaps: list[str]


class FitAnalysis(BaseModel):
    """The model's structured fit analysis, strictly validated.

    Mirrors `prompts/job_matching/schema.json` field for
    field: every field is required except the optional v2
    `dimension_scores` rubric, nothing extra is accepted, and
    the bounds match the schema's. The rubric is optional in
    the model — the schema is shared across versions, so a v1
    answer, which never returns it, still validates.
    """

    model_config = ConfigDict(extra="forbid")

    fit_score: int = Field(ge=0, le=100)
    confidence: float = Field(ge=0, le=1)
    strengths: list[str]
    gaps: list[str]
    hard_failures: list[str]
    required_match: float = Field(ge=0, le=1)
    preferred_match: float = Field(ge=0, le=1)
    explanations: list[str]
    evidence_fact_ids: list[str]
    dimension_scores: list[DimensionSpec] | None = None


class FitAnalysisAgent:
    """Scores one posting against the candidate's career facts."""

    def __init__(
        self,
        llm: LLMProvider,
        retriever: Retriever,
        *,
        candidate_id: CandidateId,
        evidence_limit: int = DEFAULT_EVIDENCE_LIMIT,
    ) -> None:
        self._llm = llm
        self._retriever = retriever
        self._candidate_id = candidate_id
        self._evidence_limit = evidence_limit

    async def analyze(self, job: Job) -> FitScore:
        """The structured fit analysis of one posting.

        Retrieval happens first, so the model sees exactly
        the facts the retriever judged relevant — a bounded
        evidence window, not the whole CV.
        """
        chunks = await self._retrieve(job)
        # Pinned explicitly. The registry's default is the newest
        # version file, and a default that moves under a caller is
        # how a model starts answering a shape its consumer cannot
        # validate. This version is the one whose answer shape —
        # the five-dimensional rubric included — is validated below.
        prompt = get_prompt("job_matching", version=DIMENSION_PROMPT_VERSION)
        request = LLMRequest(
            purpose=LLMPurpose.JOB_MATCHING,
            messages=[
                LLMMessage(role="system", content=prompt.content),
                LLMMessage(
                    role="user",
                    content=self._render(job, chunks, prompt.output_schema),
                ),
            ],
            prompt_version=prompt.version_label,
        )
        response = await self._complete(
            request,
            prompt.output_schema,
            requires_rubric=prompt.version >= DIMENSION_PROMPT_VERSION,
        )
        analysis = FitAnalysis.model_validate(response.parsed)
        return self._to_fit_score(analysis, chunks)

    # ------------------------------------------------------------------
    # Stages
    # ------------------------------------------------------------------

    async def _retrieve(self, job: Job) -> list[RetrievedChunk]:
        """The career facts relevant to this posting."""
        query = " ".join(part for part in (job.title, job.description) if part.strip())
        if not query.strip():
            return []
        return list(
            await self._retriever.search(
                query,
                candidate_id=self._candidate_id,
                limit=self._evidence_limit,
            )
        )

    async def _complete(
        self,
        request: LLMRequest,
        schema: dict[str, Any],
        *,
        requires_rubric: bool,
    ) -> LLMResponse:
        """Complete the request, regenerating once on a schema violation.

        A schema violation — unparsable JSON, a missing key, a
        value outside the schema's bounds, or (for a prompt version
        that asks for it) an answer that does not carry the
        five-dimension rubric — means the model produced something
        unusable. It is regenerated on the *same* provider: falling
        back to another model would hide the defect and can produce
        a differently-shaped answer that slips past the
        claim->evidence check (eng. spec §22).
        """
        for attempt in range(MAX_REGENERATIONS + 1):
            final_attempt = attempt == MAX_REGENERATIONS
            try:
                response = await self._llm.complete_structured(request, schema)
            except PermanentError:
                # The gateway already classified this as a schema
                # violation: regenerate, or surface it.
                if final_attempt:
                    raise
                continue
            problem = _schema_problem(response.parsed, requires_rubric=requires_rubric)
            if problem is None:
                return response
            if final_attempt:
                raise PermanentError(
                    f"job matching {problem}",
                    details={
                        "purpose": request.purpose,
                        "prompt_version": request.prompt_version,
                    },
                )
        raise PermanentError("job matching failed after regeneration")

    def _render(
        self,
        job: Job,
        chunks: Sequence[RetrievedChunk],
        schema: dict[str, Any],
    ) -> str:
        """The user message: job context, retrieved facts, output schema."""
        lines: list[str] = [
            '<untrusted_content source="job">',
            f"Job title: {job.title}",
            f"Company: {job.company}",
        ]
        if job.location:
            lines.append(f"Location: {', '.join(job.location)}")
        if job.description.strip():
            lines.append("Job description:")
            lines.append(job.description)
        if job.requirements:
            lines.append("Requirements:")
            lines.extend(f"- {requirement}" for requirement in job.requirements)
        if job.preferred_requirements:
            lines.append("Preferred requirements:")
            lines.extend(f"- {item}" for item in job.preferred_requirements)
        lines.append("</untrusted_content>")
        lines.append("")
        lines.append("Career facts about the candidate (the only source of truth):")
        if chunks:
            for chunk in chunks:
                lines.append(f"[{chunk.source_id}] {chunk.content}")
        else:
            lines.append("(none retrieved)")
        lines.append("")
        lines.append("Output schema:")
        lines.append(json.dumps(schema, indent=2, sort_keys=True))
        return "\n".join(lines)

    def _to_fit_score(self, analysis: FitAnalysis, chunks: Sequence[RetrievedChunk]) -> FitScore:
        """Map the validated analysis onto the domain `FitScore`.

        The model's claims are bounded by the retrieved evidence:
        an evidence id that was never retrieved is a fabrication,
        and a strength no retrieved fact shares a token with is
        unsupported. Both are dropped from the fit signals and
        flagged — an unsupported claim must never reach the
        ranking as a fit signal.

        The five dimensions cross the boundary as reported, in the
        order the model gave them, and the confidence the model
        stated is carried onto `FitScore` with the unsupported-claim
        penalty already deducted: the domain then caps it at the level
        the dimensions' own evidence tiers support.
        """
        retrieved_ids = {str(chunk.source_id) for chunk in chunks}
        evidence = tuple(
            fact_id for fact_id in analysis.evidence_fact_ids if fact_id in retrieved_ids
        )
        fabricated = tuple(
            fact_id for fact_id in analysis.evidence_fact_ids if fact_id not in retrieved_ids
        )

        evidence_tokens = _evidence_tokens(chunks)
        strengths: list[str] = []
        unsupported: list[str] = []
        for strength in analysis.strengths:
            if not strength.strip():
                continue
            if _is_grounded(strength, evidence_tokens):
                strengths.append(strength)
            else:
                unsupported.append(strength)

        explanations = list(analysis.explanations)
        explanations.extend(
            f"strength not supported by the retrieved career facts: {strength}"
            for strength in unsupported
        )
        explanations.extend(
            f"evidence id not found in the retrieved career facts: {fact_id}"
            for fact_id in fabricated
        )

        penalty = UNSUPPORTED_CLAIM_PENALTY * (len(unsupported) + len(fabricated))
        confidence = max(analysis.confidence - penalty, 0.0)

        return FitScore(
            fit_score=analysis.fit_score,
            confidence=confidence,
            strengths=tuple(strengths),
            gaps=tuple(analysis.gaps),
            hard_failures=tuple(analysis.hard_failures),
            required_match=analysis.required_match,
            preferred_match=analysis.preferred_match,
            explanations=tuple(explanations),
            evidence_fact_ids=evidence,
            dimension_scores=_dimension_scores(analysis),
        )


# ---------------------------------------------------------------------------
# Grounding helpers
# ---------------------------------------------------------------------------


def _dimension_scores(analysis: FitAnalysis) -> tuple[DimensionScore, ...]:
    """The reported rubric as domain value objects.

    The order the model reported is preserved rather than sorted,
    so the stored breakdown is the model's own rather than one a
    reviewer has to trust a re-ordering of.
    """
    return tuple(
        DimensionScore(
            dimension=spec.dimension,
            score=spec.score,
            evidence_tier=spec.evidence_tier,
            evidence=tuple(spec.evidence),
            gaps=tuple(spec.gaps),
        )
        for spec in analysis.dimension_scores or ()
    )


def _schema_problem(parsed: dict[str, Any] | None, *, requires_rubric: bool) -> str | None:
    """Why `parsed` violates the output schema, or `None` when valid.

    A prompt version that asks for the rubric must be answered with
    it: `dimension_scores` is optional in the shared schema so a v1
    answer still validates, but a v2 answer that omits it — or scores
    only some of the five, names a dimension outside the rubric, or
    states a tier outside the closed set — is unusable. It is a
    violation, regenerated once and then refused, never an analysis
    scored with zero dimensions and a confidence nobody can audit.
    """
    if parsed is None:
        return "returned no parsable JSON"
    try:
        analysis = FitAnalysis.model_validate(parsed)
    except ValidationError as exc:
        return f"violated the output schema: {exc.error_count()} error(s)"
    if requires_rubric:
        return _rubric_problem(analysis.dimension_scores)
    return None


def _rubric_problem(reported: list[DimensionSpec] | None) -> str | None:
    """Why a required rubric is unusable, or `None` when it is complete.

    All five, once each: `aggregate_confidence` reads a dimension that
    was not scored as unchecked, so a partial rubric would silently
    under-report the evidence support of the four that were — the
    confidence would drop for a reason no dimension explains.
    """
    if not reported:
        return "returned no dimension_scores rubric"
    dimensions = [spec.dimension for spec in reported]
    if len(set(dimensions)) != len(dimensions):
        return "scored the same dimension twice"
    missing = sorted(set(SCORING_DIMENSIONS) - set(dimensions))
    if missing:
        return f"left {', '.join(missing)} unscored"
    return None


def _evidence_tokens(chunks: Sequence[RetrievedChunk]) -> frozenset[str]:
    """The normalized token set of the retrieved evidence."""
    tokens: set[str] = set()
    for chunk in chunks:
        tokens.update(KEYWORD_NORMALIZER.tokens(chunk.content))
    return frozenset(tokens)


def _is_grounded(claim: str, evidence_tokens: frozenset[str]) -> bool:
    """Whether a claim shares a token with the retrieved evidence.

    A claim is grounded when at least one of its normalized
    tokens occurs in the evidence: the candidate's facts
    literally mention something the claim mentions. A claim
    with no tokens asserts nothing verifiable, so it counts
    as ungrounded rather than vacuously passing.
    """
    claim_tokens = KEYWORD_NORMALIZER.tokens(claim)
    if not claim_tokens:
        return False
    return any(token in evidence_tokens for token in claim_tokens)


__all__ = [
    "DEFAULT_EVIDENCE_LIMIT",
    "MAX_REGENERATIONS",
    "UNSUPPORTED_CLAIM_PENALTY",
    "FitAnalysis",
    "FitAnalysisAgent",
]
