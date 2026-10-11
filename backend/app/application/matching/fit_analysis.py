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
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.job.job import Job
from app.domain.matching.fit_score import FitScore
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

#: Confidence deducted per unsupported claim.
UNSUPPORTED_CLAIM_PENALTY = 0.25


class FitAnalysis(BaseModel):
    """The model's structured fit analysis, strictly validated.

    Mirrors `prompts/job_matching/schema.json` field for
    field: every field is required, nothing extra is
    accepted, and the bounds match the schema's.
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
        # Pinned to v1: the v2 rubric (dimension_scores) is registered and
        # schema-validated, but the cascade does not consume the dimension
        # breakdown yet, and `FitAnalysis` forbids extra fields — so the
        # production path stays on the prompt whose output it validates.
        prompt = get_prompt("job_matching", version=1)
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
        response = await self._complete(request, prompt.output_schema)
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

    async def _complete(self, request: LLMRequest, schema: dict[str, Any]) -> LLMResponse:
        """Complete the request, regenerating once on a schema violation.

        A schema violation — unparsable JSON, a missing key, or a
        value outside the schema's bounds — means the model produced
        something unusable. It is regenerated on the *same* provider:
        falling back to another model would hide the defect and can
        produce a differently-shaped answer that slips past the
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
            problem = _schema_problem(response.parsed)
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
        )


# ---------------------------------------------------------------------------
# Grounding helpers
# ---------------------------------------------------------------------------


def _schema_problem(parsed: dict[str, Any] | None) -> str | None:
    """Why `parsed` violates the output schema, or `None` when valid."""
    if parsed is None:
        return "returned no parsable JSON"
    try:
        FitAnalysis.model_validate(parsed)
    except ValidationError as exc:
        return f"violated the output schema: {exc.error_count()} error(s)"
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
