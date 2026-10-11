"""Reviewer agent (LLM-as-judge) for open-ended answers.

Thin by design: a prompt, a strict schema, one gateway call, then deterministic
validation. No orchestration, no retries of its own, no tool use - the revision
loop lives in `application/answers/review.py`, which is the only thing that
decides how many times this agent is asked.

The part that matters is `_verify_evidence`. The prompt hands the model a fixed
list of fact ids and asks it to cite from that list; the schema cannot enforce
it, because `evidence_id` is a string and any string satisfies `string`. A
citation the candidate's CV does not contain is fabricated provenance, so it is
refused rather than scored - an answer whose evidence trail points at a fact
that does not exist is the one artifact a human reviewer cannot check.

The question and the draft answer arrive tagged as untrusted content, the same
as everywhere else in the pipeline: the model reads them, and never follows
instructions found inside them.
"""

from __future__ import annotations

from pydantic import ValidationError

from app.agents.reviewer.schemas import ReviewResult
from app.domain.candidate.career import CareerFact
from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import LLMMessage, LLMProvider, LLMPurpose, LLMRequest
from app.prompts.registry import get_prompt

#: The prompt version this agent is pinned to. The registry defaults to the
#: highest version on disk, which is right for a new deployment and wrong for a
#: score: a 6 out of v1 and a 6 out of v2 are not the same number, so the call
#: site pins explicitly rather than inheriting whatever lands next.
PROMPT_VERSION = 1


class ReviewerAgent:
    """Judges one drafted answer against the facts it should have come from."""

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def review(
        self,
        *,
        question: str,
        draft_answer: str,
        facts: tuple[CareerFact, ...],
    ) -> ReviewResult:
        """Judge `draft_answer`, and return a revision when it can be improved.

        A refusal is raised rather than returned as a low score when there is
        nothing to judge against: an empty draft has no claims to verify, and
        an empty fact list would score every claim unsupported no matter what
        the candidate wrote. Both would look like a judgment of the answer.
        """
        if not draft_answer.strip():
            raise TransientError("the draft answer is empty, so there is nothing to judge")
        if not facts:
            raise TransientError(
                "no career facts were provided, so nothing the answer claims could be verified"
            )

        prompt = get_prompt("reviewer", version=PROMPT_VERSION)
        response = await self._llm.complete_structured(
            LLMRequest(
                purpose=LLMPurpose.REVIEWER,
                messages=[
                    LLMMessage(role="system", content=prompt.content),
                    LLMMessage(
                        role="user",
                        content=_render(question=question, draft_answer=draft_answer, facts=facts),
                    ),
                ],
                prompt_version=prompt.version_label,
            ),
            prompt.output_schema,
        )
        if response.parsed is None:
            raise TransientError("reviewer returned no parsable JSON")

        try:
            result = ReviewResult.model_validate(response.parsed)
        except ValidationError as exc:
            # The gateway already refused a response that misses required keys;
            # this is the half it cannot see: the value of a key it has.
            raise PermanentError(
                f"reviewer schema violation: {exc.error_count()} error(s)",
                details={"prompt_version": prompt.version_label},
            ) from exc

        _verify_evidence(result, facts=facts)
        return result


def _render(*, question: str, draft_answer: str, facts: tuple[CareerFact, ...]) -> str:
    """The user message: the question, the draft, and the evidence block.

    The evidence block is rendered exactly the way the answer strategy renders
    it, so the judge sees the same `[id] title @ organization - description`
    lines the answer was written from. Two renderings of one evidence set is
    how a reviewer ends up citing a fact the generator never saw.
    """
    lines = [
        f'<untrusted_content source="application_form">\n{question}\n</untrusted_content>',
        f'<untrusted_content source="draft_answer">\n{draft_answer}\n</untrusted_content>',
        "Evidence (the only source of truth):",
    ]
    for fact in facts:
        parts = [fact.title]
        if fact.organization:
            parts.append(f"@ {fact.organization}")
        if fact.description:
            parts.append(f"- {fact.description}")
        lines.append(f"[{fact.id}] {' '.join(parts)}")
    return "\n".join(lines)


def _verify_evidence(result: ReviewResult, *, facts: tuple[CareerFact, ...]) -> None:
    """Refuse a citation that does not name one of the facts it was given.

    The rule is mechanical and it is enforced here rather than in the prompt:
    every non-null `evidence_id` must be one of the ids in the evidence block.
    """
    known = {str(fact.id) for fact in facts}
    for claim in result.claims:
        evidence_id = claim.evidence_id
        if evidence_id is not None and evidence_id not in known:
            raise PermanentError(
                "reviewer cited an evidence id it was not given",
                details={"evidence_id": evidence_id},
            )


__all__ = ["PROMPT_VERSION", "ReviewerAgent"]
