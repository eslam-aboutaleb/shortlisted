"""The reviewer's output: a score, per-claim verdicts, and a revision.

`extra="forbid"` on every model, mirroring `prompts/reviewer/schema.json`. A
model that invents a key - a `notes` field, a `category` - is rejected rather
than stored with an unread extra, the same rule the extraction schemas hold.

The shape is deliberately a single judgment plus a revision rather than a
conversation: the loop stores no state between calls, so the score it compares
against the threshold is always the score of the answer the candidate would
actually read.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReviewClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: One atomic claim lifted from the draft answer, in the answer's words.
    text: str = Field(min_length=1)
    #: `supported` - a cited fact backs the whole claim; `partial` - a fact is
    #: related but does not carry it; `unsupported` - no provided fact does.
    verdict: Literal["supported", "partial", "unsupported"]
    #: A fact id from the evidence block this claim was judged against. `None`
    #: is only honest for an unsupported claim: nothing backs it, so citing
    #: something would be the fabrication the review exists to catch.
    evidence_id: str | None = None


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Overall quality, 0-10, truthfulness first.
    score: int = Field(ge=0, le=10)
    claims: list[ReviewClaim]
    #: The judge's own rewrite. Returns the draft unchanged when it cannot be
    #: improved without inventing something.
    revised_answer: str
    #: Which revision step produced this judgment, 1-based.
    iterations: int = Field(ge=1)


__all__ = ["ReviewClaim", "ReviewResult"]
