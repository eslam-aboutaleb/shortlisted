"""Per-posting work-authorization sponsorship signals (plan 29).

A posting either says it sponsors, says it does not, or says
nothing at all — and the three are different answers to the same
question. The candidate who needs sponsorship and the candidate
who does not read the same sentence differently, so the text is
read once, here, as a tier: :attr:`SponsorshipTier.OFFER`,
:attr:`SponsorshipTier.REFUSAL` or :attr:`SponsorshipTier.SILENCE`.

The analysis is deterministic phrase matching and nothing else —
no model, no network, no clock, no randomness. That is the same
discipline the hard filters hold, and it buys three things the
alternative does not: the same posting always yields the same
tier, a run is reproducible from its inputs, and the vocabulary
that decides the answer is a frozen tuple an auditor can read in
one sitting.

Two properties of the matcher do the real work:

* **Phrase boundaries.** A phrase is anchored on word boundaries and
  carries an optional plural, so ``sponsorship`` matches
  ``sponsorships`` while never firing inside a longer word, and
  ``not sponsor`` matches "will not sponsor" but does not reach
  inside ``cannot sponsor`` — which is why ``cannot sponsor`` needs
  an entry of its own.
* **Refusal is decided first.** A posting that both offers and
  refuses has conflicting terms — "we sponsor this role but not
  that one" — and no phrase list can resolve which clause governs
  the posting the candidate is looking at. The candidate who asked
  to be filtered out of refusals is not served by a guess in
  their favour, so an explicit refusal anywhere in the text is
  decisive. That is also why ``"will not sponsor"`` is a refusal
  and not an offer: the negation is attached to the verb, and the
  verb is what the offer phrase claims.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from app.domain.job.job import Job
from app.domain.job_search.preferences import SponsorshipPolicy


class SponsorshipTier(StrEnum):
    """What a posting says about sponsoring work authorization.

    `OFFER` is the posting claiming it sponsors, `REFUSAL` is it
    claiming it does not, and `SILENCE` is it saying neither — which
    is a gap to surface, never a third kind of answer.
    """

    OFFER = "offer"
    REFUSAL = "refusal"
    SILENCE = "silence"


#: Phrases that state the employer sponsors work authorization. Matched
#: case-insensitively on word boundaries, with an optional plural, over
#: the case-folded, whitespace-collapsed corpus.
SPONSORSHIP_OFFER_PHRASES: Final[tuple[str, ...]] = (
    "visa sponsorship",
    "visa sponsor",
    "sponsor visa",
    "sponsoring visa",
    "sponsor your visa",
    "will sponsor",
    "we sponsor",
    "we are sponsoring",
    "can sponsor",
    "able to sponsor",
    "happy to sponsor",
    "sponsorship available",
    "sponsorship is available",
    "sponsorship offered",
    "sponsorship is offered",
    "sponsorship provided",
    "sponsorship is provided",
    "offers sponsorship",
    "offer sponsorship",
    "provides sponsorship",
    "provide sponsorship",
    "sponsorship opportunities",
    "h-1b sponsorship",
    "h1b sponsorship",
    "green card sponsorship",
    "work permit sponsorship",
    "relocation sponsorship",
)

#: Phrases that state the employer does not sponsor. Evaluated before
#: the offers: an explicit refusal is decisive, so a posting carrying
#: both is a refusal. The negated verbs live here explicitly —
#: ``not sponsor`` covers "will not sponsor" and "does not sponsor",
#: while ``cannot sponsor`` needs its own entry because word boundaries
#: keep ``not`` inside the word ``cannot`` from matching it.
SPONSORSHIP_REFUSAL_PHRASES: Final[tuple[str, ...]] = (
    "not sponsor",
    "not sponsoring",
    "cannot sponsor",
    "can not sponsor",
    "could not sponsor",
    "unable to sponsor",
    "unable to provide sponsorship",
    "not able to sponsor",
    "not offer sponsorship",
    "not offer visa sponsorship",
    "not offering sponsorship",
    "not offering visa sponsorship",
    "not provide sponsorship",
    "not providing sponsorship",
    "no sponsorship",
    "no visa sponsorship",
    "no visa sponsor",
    "no employment visa",
    "no work visa",
    "no h-1b",
    "no h1b",
    "sponsorship unavailable",
    "sponsorship is not available",
    "sponsorship not available",
    "sponsorship is not offered",
    "sponsorship not offered",
    "sponsorship is not provided",
    "sponsorship not provided",
    "without sponsorship",
    "without visa sponsorship",
    "cannot provide sponsorship",
    "cannot offer sponsorship",
    "must be authorized to work",
    "must be legally authorized",
    "must already be authorized",
    "must have work authorization",
    "work authorization is required",
    "work authorization required",
)

#: The bounded label vocabularies of the `jobagent_sponsorship_signals_total`
#: counter: the tier and the policy that read it. Both are closed sets, so
#: the pair is one of six values and never a series per posting.
SPONSORSHIP_TIER_LABELS: Final[tuple[str, ...]] = tuple(tier.value for tier in SponsorshipTier)
SPONSORSHIP_POLICY_LABELS: Final[tuple[str, ...]] = tuple(
    policy.value for policy in SponsorshipPolicy
)


def _pattern(phrase: str) -> re.Pattern[str]:
    """One boundary-anchored, optionally plural pattern for `phrase`."""
    return re.compile(r"\b" + re.escape(phrase) + r"s?\b", re.IGNORECASE)


#: Compiled in list order, so the phrase a tier reports is the first one
#: that matched and the same posting always reports the same one.
_OFFER_MATCHERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (phrase, _pattern(phrase)) for phrase in SPONSORSHIP_OFFER_PHRASES
)
_REFUSAL_MATCHERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (phrase, _pattern(phrase)) for phrase in SPONSORSHIP_REFUSAL_PHRASES
)


@dataclass(frozen=True, slots=True)
class SponsorshipSignal:
    """What one posting says about sponsoring work authorization.

    `phrase` is the decisive phrase from the frozen vocabulary — the
    audit trail behind the tier — and is `None` for silence, where
    nothing matched and there is nothing to cite.
    """

    tier: SponsorshipTier
    phrase: str | None = None

    @property
    def is_explicit_offer(self) -> bool:
        """Whether the posting states that it sponsors."""
        return self.tier is SponsorshipTier.OFFER

    @property
    def is_explicit_refusal(self) -> bool:
        """Whether the posting states that it does not sponsor."""
        return self.tier is SponsorshipTier.REFUSAL

    @property
    def is_silent(self) -> bool:
        """Whether the posting says nothing either way."""
        return self.tier is SponsorshipTier.SILENCE


def analyze_sponsorship(job: Job) -> SponsorshipSignal:
    """Read `job`'s sponsorship stance from its text.

    The corpus is the description plus the requirement lines: the two
    fields where a posting states its own eligibility terms. Refusal is
    decided first, so any explicit refusal makes the posting a refusal
    whatever it also offers; then an offer; then silence.

    Pure — no clock, no randomness, no I/O — so the same posting always
    reads the same way, in a run and in a test.
    """
    corpus = re.sub(r"\s+", " ", " ".join((job.description, *job.requirements))).casefold()
    refusal = _matched_phrase(corpus, _REFUSAL_MATCHERS)
    if refusal is not None:
        return SponsorshipSignal(SponsorshipTier.REFUSAL, refusal)
    offer = _matched_phrase(corpus, _OFFER_MATCHERS)
    if offer is not None:
        return SponsorshipSignal(SponsorshipTier.OFFER, offer)
    return SponsorshipSignal(SponsorshipTier.SILENCE)


def signal_labels(signal: SponsorshipSignal, policy: SponsorshipPolicy) -> dict[str, str]:
    """The bounded metric labels for one analyzed posting.

    The label pair is drawn from the two closed vocabularies above, so
    a scrape carries six series no matter how many postings pass
    through the pipeline. Callers must not widen it: the posting, the
    company and the source belong in the log line and the span, where
    each costs one value rather than one series.
    """
    return {"tier": signal.tier.value, "policy": policy.value}


def _matched_phrase(
    corpus: str,
    matchers: tuple[tuple[str, re.Pattern[str]], ...],
) -> str | None:
    """The first phrase, in list order, that appears in `corpus`."""
    for phrase, matcher in matchers:
        if matcher.search(corpus):
            return phrase
    return None


__all__ = [
    "SPONSORSHIP_OFFER_PHRASES",
    "SPONSORSHIP_POLICY_LABELS",
    "SPONSORSHIP_REFUSAL_PHRASES",
    "SPONSORSHIP_TIER_LABELS",
    "SponsorshipSignal",
    "SponsorshipTier",
    "analyze_sponsorship",
    "signal_labels",
]
