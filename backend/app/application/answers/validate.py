"""Claim-level truthfulness validation (spec §16, §21, §63; eng. spec §38).

The truthfulness validator is the answer pipeline's
security boundary: every claim of a generated answer
must map to evidence in the career knowledge base.
The check is deliberately two-stage:

* **Claim extraction** is done by the model - it is
  good at splitting a sentence into atomic claims.
* **Evidence mapping** is deterministic - token
  overlap plus exact numeric matching - because a
  security gate must be reproducible. The same
  answer and the same knowledge base always yield
  the same verdict.

A claim is supported when its salient tokens
overlap a fact's tokens at or above
`SUPPORT_THRESHOLD` *and* every number in the claim
appears in that fact's own text (reusing the
numeric-claim multiset comparison from resume
validation). An answer with any unsupported claim is
BLOCKed whole: it is never trimmed, because a
trimmed answer is still an answer the candidate
never approved.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.domain.candidate.career import (
    CareerFact,
    CareerKnowledgeBase,
)
from app.domain.common.errors import TransientError
from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.ports import (
    LLMMessage,
    LLMProvider,
    LLMPurpose,
    LLMRequest,
)
from app.domain.resume.validation import numeric_claims, validate_claims
from app.prompts.registry import get_prompt

#: A claim is supported when at least this fraction of
#: its salient tokens appears in the supporting fact.
SUPPORT_THRESHOLD = 0.5

#: Tokens that appear in claims but carry no identifying
#: information: pronouns and auxiliaries the normalizer
#: does not already drop, plus the generic nouns and
#: verbs ("experience", "years", "used") that surround
#: the content of a claim without being part of it.
_CLAIM_FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "i",
        "me",
        "my",
        "am",
        "have",
        "has",
        "had",
        "experience",
        "experiences",
        "year",
        "years",
        "month",
        "months",
        "used",
        "using",
        "use",
        "uses",
        "worked",
        "working",
        "work",
        "works",
    }
)


class Verdict(StrEnum):
    """The validator's decision."""

    PASS = "pass"  # noqa: S105 - a verdict name, not a secret
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class Claim:
    """One atomic claim, and the evidence that backs it."""

    text: str
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TruthfulnessReport:
    """The verdict of validating an answer's claims."""

    verdict: Verdict
    claims: tuple[Claim, ...] = ()
    evidence: tuple[str, ...] = ()
    unsupported_claims: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return self.verdict is Verdict.PASS

    @property
    def grounded(self) -> bool:
        return not self.unsupported_claims


class TruthfulnessValidator:
    """Validates an answer's claims against the knowledge base.

    The validator does not trust the answer's own
    evidence ids: it re-derives the evidence from the
    knowledge base, so a generator that cites evidence
    it did not use is still checked against what the
    CV actually says.
    """

    def __init__(self, llm: LLMProvider, knowledge: CareerKnowledgeBase) -> None:
        self._llm = llm
        self._knowledge = knowledge

    async def validate(self, answer: Any) -> TruthfulnessReport:
        text = str(getattr(answer, "answer", answer)).strip()
        if not text:
            return TruthfulnessReport(verdict=Verdict.PASS)
        claims = await self._extract_claims(text)
        if not claims:
            raise TransientError("claim extraction returned no claims")
        mapped: list[Claim] = []
        unsupported: list[str] = []
        evidence: list[str] = []
        for text_claim in claims:
            supporting = self._supporting_facts(text_claim)
            if supporting and self._numbers_match(text_claim, supporting):
                ids = tuple(fact.id for fact in supporting)
                mapped.append(Claim(text=text_claim, evidence_ids=ids))
                evidence.extend(ids)
            else:
                mapped.append(Claim(text=text_claim))
                unsupported.append(text_claim)
        return TruthfulnessReport(
            verdict=Verdict.PASS if not unsupported else Verdict.BLOCK,
            claims=tuple(mapped),
            evidence=tuple(dict.fromkeys(evidence)),
            unsupported_claims=tuple(unsupported),
        )

    async def _extract_claims(self, text: str) -> list[str]:
        prompt = get_prompt("validation")
        response = await self._llm.complete_structured(
            LLMRequest(
                purpose=LLMPurpose.VALIDATION,
                messages=[
                    LLMMessage(role="system", content=prompt.content),
                    LLMMessage(role="user", content=text),
                ],
                prompt_version=prompt.version_label,
            ),
            prompt.output_schema,
        )
        if response.parsed is None:
            raise TransientError("claim extraction returned no parsable JSON")
        raw = response.parsed.get("claims")
        if not isinstance(raw, list):
            raise TransientError("claim extraction returned no claims list")
        return [str(item).strip() for item in raw if isinstance(item, str) and item.strip()]

    def _supporting_facts(self, claim: str) -> tuple[CareerFact, ...]:
        salient = _salient_tokens(claim)
        if not salient:
            return ()
        return tuple(
            fact
            for fact in self._knowledge.facts
            if len(salient & set(fact.keywords())) / len(salient) >= SUPPORT_THRESHOLD
        )

    def _numbers_match(self, claim: str, supporting: tuple[CareerFact, ...]) -> bool:
        claim_numbers = numeric_claims(claim)
        if not claim_numbers:
            return True
        parts: list[str] = []
        for fact in supporting:
            parts.extend(part for part in (fact.title, fact.organization, fact.description) if part)
            parts.extend(span.excerpt for span in fact.evidence)
        return validate_claims(" ".join(parts), claim).valid


def _salient_tokens(text: str) -> set[str]:
    """The claim's content tokens: what a claim is about."""
    return set(KEYWORD_NORMALIZER.tokens(text)) - _CLAIM_FUNCTION_WORDS


__all__ = [
    "SUPPORT_THRESHOLD",
    "Claim",
    "TruthfulnessReport",
    "TruthfulnessValidator",
    "Verdict",
]
