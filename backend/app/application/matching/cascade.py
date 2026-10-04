"""The fit-scoring cascade (spec §15, §65).

The cascade is the pipeline's `JobScorer` hook. Three
stages, cheapest first:

1. **Rule filter** — a deterministic check of the
   posting's parsed requirements against the candidate
   profile. A job that fails here never reaches an
   embedding or the model: a provable mismatch is not
   worth a vector, let alone a token.
2. **Embedding pre-screen** — the posting's semantic
   similarity to the candidate profile. An obvious
   mismatch is pruned before the model is consulted.
3. **LLM analysis** — only finalists reach the model.

Job embeddings and analyses are cached, content-hash
keyed and LRU-bounded, exactly like the embeddings
provider: a second run of the same posting is free.

The candidate profile is derived from the verified
career facts — experience years through the canonical
overlap-aware computation, technologies from skill
facts plus the candidate's stated technologies
(`SearchPreferences.technologies` is documented as
"the candidate's technologies (for matching)").
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

from app.application.matching.fit_analysis import FitAnalysisAgent
from app.domain.candidate.career import CareerFact, FactCategory
from app.domain.candidate.experience import (
    ExperienceInterval,
    compute_total_experience,
)
from app.domain.common.clock import Clock
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import KEYWORD_NORMALIZER, stable_hash
from app.domain.job.events import ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.matching.fit_score import FitScore
from app.domain.matching.requirements import parse_requirements
from app.domain.ports import EmbeddingProvider

#: The similarity a posting must reach to be a finalist.
#:
#: Deliberately conservative: the pre-screen exists to
#: prune *obvious* mismatches before the model is
#: consulted, not to make fine-grained decisions — those
#: belong to the model and the ranking. A real embedding
#: of an unrelated posting against a profile lands well
#: below this; a related one lands above it.
DEFAULT_SIMILARITY_THRESHOLD = 0.2

#: Upper bound on the in-process caches, mirroring the
#: embeddings provider: a long-lived process scoring
#: many postings must not grow them without limit.
CACHE_MAX_ENTRIES = 512

#: Words that establish leadership or management
#: experience in a career fact.
_LEADERSHIP_MARKERS: tuple[str, ...] = (
    "leadership",
    "leader",
    "led a team",
    "tech lead",
    "team lead",
    "leading",
)
_MANAGEMENT_MARKERS: tuple[str, ...] = (
    "management",
    "manager",
    "managing",
    "managed",
)


@dataclass(frozen=True, slots=True)
class RequirementsProfile:
    """The requirements-relevant view of the candidate.

    Derived from the verified career facts plus the
    candidate's stated technologies; the rule filter
    evaluates a posting's requirements against it.
    """

    years: int = 0
    technologies: frozenset[str] = frozenset()
    leadership: bool = False
    management: bool = False


class FitScoringCascade:
    """The fit-scoring cascade: rule filter, pre-screen, model."""

    def __init__(
        self,
        *,
        analyzer: FitAnalysisAgent,
        embeddings: EmbeddingProvider,
        candidate_id: CandidateId,
        facts: Sequence[CareerFact] = (),
        clock: Clock,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    ) -> None:
        self._analyzer = analyzer
        self._embeddings = embeddings
        self._candidate_id = candidate_id
        self._facts = tuple(facts)
        self._clock = clock
        self._similarity_threshold = similarity_threshold
        # Content-hash keyed, LRU-bounded, mirroring the
        # embeddings provider's cache. Documents and queries
        # are cached separately: a provider may encode them
        # in different spaces, and a shared cache would then
        # silently compare incomparable vectors.
        self._document_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._query_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._analysis_cache: OrderedDict[str, FitScore] = OrderedDict()

    @property
    def candidate_id(self) -> CandidateId:
        """The candidate this cascade scores for."""
        return self._candidate_id

    @property
    def similarity_threshold(self) -> float:
        """The pre-screen's similarity cutoff."""
        return self._similarity_threshold

    async def analyze(self, job: Job, *, preferences: SearchPreferences) -> FitScore:
        """The structured fit analysis of one posting.

        The cache key covers everything the analysis
        depends on — the posting's content and the
        candidate profile — so a re-run of an unchanged
        posting under the same profile is free.
        """
        profile = self._candidate_profile(preferences)
        cache_key = stable_hash(
            _job_content_hash(job),
            _profile_key(profile),
        )
        cached = _lookup(self._analysis_cache, cache_key)
        if cached is not None:
            return cached

        # Stage 1: the deterministic rule filter.
        requirements = parse_requirements(_requirement_text(job))
        evaluation = requirements.evaluate(
            years=profile.years,
            technologies=tuple(profile.technologies),
            leadership=profile.leadership,
            management=profile.management,
        )
        if evaluation.hard_failures:
            return _remember(
                self._analysis_cache,
                cache_key,
                FitScore(
                    fit_score=0,
                    confidence=1.0,
                    gaps=evaluation.gaps,
                    hard_failures=evaluation.hard_failures,
                    explanations=("failed the deterministic requirement filter",),
                ),
            )

        # Stage 2: the embedding pre-screen.
        similarity = await self._similarity(job)
        if similarity < self._similarity_threshold:
            return _remember(
                self._analysis_cache,
                cache_key,
                FitScore(
                    fit_score=0,
                    confidence=0.0,
                    explanations=(
                        f"semantic similarity {similarity:.2f} is below "
                        f"the {self._similarity_threshold:.2f} "
                        "pre-screen threshold",
                    ),
                ),
            )

        # Stage 3: the model, for finalists only.
        fit = await self._analyzer.analyze(job)
        return _remember(self._analysis_cache, cache_key, fit)

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        """The pipeline-facing projection of :meth:`analyze`.

        Satisfies `JobScorer` from `domain/job/events.py`,
        so the discovery pipeline calls it on the shortlist
        and emits `job.scored` with the full analysis in
        the outcome's details.
        """
        fit = await self.analyze(job, preferences=preferences)
        return ScoreOutcome(score=fit.fit_score, details=fit.to_dict())

    # ------------------------------------------------------------------
    # Candidate profile
    # ------------------------------------------------------------------

    def _candidate_profile(self, preferences: SearchPreferences) -> RequirementsProfile:
        """The candidate profile the requirements are checked against.

        Experience years come from the canonical
        overlap-aware computation over the dated facts —
        never from a model's claim. Technologies come from
        skill facts plus the candidate's stated
        technologies. Leadership and management come from
        what the facts actually say.
        """
        intervals: list[ExperienceInterval] = []
        technologies: set[str] = set()
        leadership = False
        management = False
        for fact in self._facts:
            if fact.category in (
                FactCategory.EXPERIENCE,
                FactCategory.PROJECT,
            ):
                intervals.append(
                    ExperienceInterval(
                        started_on=fact.started_on,
                        ended_on=fact.ended_on,
                        months_duration=fact.months_duration,
                    )
                )
            if fact.category is FactCategory.SKILL:
                technologies.update(KEYWORD_NORMALIZER.tokens(fact.title))
            text = " ".join(
                part for part in (fact.title, fact.description) if part and part.strip()
            )
            lowered = text.casefold()
            leadership = leadership or any(marker in lowered for marker in _LEADERSHIP_MARKERS)
            management = management or any(marker in lowered for marker in _MANAGEMENT_MARKERS)
        months = compute_total_experience(
            intervals,
            reference=self._clock.now().date(),
        )
        # The candidate's stated technologies count: the
        # preferences field is documented as the candidate's
        # own technologies, for matching.
        technologies.update(KEYWORD_NORMALIZER.tokens(" ".join(preferences.technologies)))
        return RequirementsProfile(
            years=months // 12,
            technologies=frozenset(technologies),
            leadership=leadership,
            management=management,
        )

    # ------------------------------------------------------------------
    # Embedding pre-screen
    # ------------------------------------------------------------------

    async def _similarity(self, job: Job) -> float:
        """The posting's cosine similarity to the candidate profile."""
        profile_text = _profile_text(self._facts)
        job_text = _job_text(job)
        if not profile_text.strip() or not job_text.strip():
            return 0.0
        profile_vector = await self._embed_document(profile_text)
        job_vector = await self._embed_query(job_text)
        return _cosine(profile_vector, job_vector)

    async def _embed_document(self, text: str) -> list[float]:
        """The profile-side embedding of `text`, cached by content hash."""
        return await self._embed(text, self._document_cache, as_document=True)

    async def _embed_query(self, text: str) -> list[float]:
        """The query-side embedding of `text`, cached by content hash."""
        return await self._embed(text, self._query_cache, as_document=False)

    async def _embed(
        self,
        text: str,
        cache: OrderedDict[str, list[float]],
        *,
        as_document: bool,
    ) -> list[float]:
        key = stable_hash(text)
        cached = _lookup(cache, key)
        if cached is not None:
            return list(cached)
        if as_document:
            vector = (await self._embeddings.embed_documents([text]))[0]
        else:
            vector = await self._embeddings.embed_query(text)
        _remember(cache, key, list(vector))
        return list(vector)


# ---------------------------------------------------------------------------
# Content hashing
# ---------------------------------------------------------------------------


def _job_content_hash(job: Job) -> str:
    """A hash of the posting content that feeds the analysis."""
    return stable_hash(
        job.title,
        job.company,
        job.description,
        *job.requirements,
        *job.preferred_requirements,
        *job.skills,
        " ".join(job.location),
        job.seniority.value if job.seniority is not None else "",
        job.remote_type.value if job.remote_type is not None else "",
        job.employment_type.value if job.employment_type is not None else "",
    )


def _profile_key(profile: RequirementsProfile) -> str:
    """A hash of the candidate profile the analysis depends on."""
    return stable_hash(
        str(profile.years),
        *sorted(profile.technologies),
        str(profile.leadership),
        str(profile.management),
    )


def _requirement_text(job: Job) -> str:
    """The posting text the requirements are parsed from.

    Only the structured requirement fields are parsed. The
    description is prose context for the model, not a
    requirements source: parsing it would turn every
    technology a role *involves* into a hard requirement,
    vetoing good postings whose description merely names a
    technology the candidate has not used.
    """
    return "\n".join([*job.requirements, *job.preferred_requirements])


def _profile_text(facts: Sequence[CareerFact]) -> str:
    """The candidate profile text the pre-screen embeds."""
    parts: list[str] = []
    for fact in facts:
        parts.append(fact.title)
        if fact.organization:
            parts.append(fact.organization)
        if fact.description:
            parts.append(fact.description)
    return " ".join(parts)


def _job_text(job: Job) -> str:
    """The posting text the pre-screen embeds."""
    return " ".join(part for part in (job.title, job.description) if part.strip())


# ---------------------------------------------------------------------------
# Vector math and cache helpers
# ---------------------------------------------------------------------------


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity, `0.0` for a zero or ragged vector.

    A zero vector carries no direction, and a ragged vector
    is a provider defect; both fail safe to "no similarity",
    which prunes the posting before the model is paid for.
    """
    if len(left) != len(right):
        return 0.0
    dot = sum(x * y for x, y in zip(left, right, strict=True))
    norm_left = math.sqrt(sum(x * x for x in left))
    norm_right = math.sqrt(sum(y * y for y in right))
    if norm_left == 0.0 or norm_right == 0.0:
        return 0.0
    return dot / (norm_left * norm_right)


def _lookup[T](cache: OrderedDict[str, T], key: str) -> T | None:
    """The cached value for `key`, refreshed as most-recently-used."""
    value = cache.get(key)
    if value is not None:
        cache.move_to_end(key)
    return value


def _remember[T](cache: OrderedDict[str, T], key: str, value: T) -> T:
    """Store `value` for `key`, evicting the LRU entry past the bound.

    Returns `value`, so a caller can store and return in one step.
    """
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > CACHE_MAX_ENTRIES:
        cache.popitem(last=False)
    return value


__all__ = [
    "CACHE_MAX_ENTRIES",
    "DEFAULT_SIMILARITY_THRESHOLD",
    "FitScoringCascade",
    "RequirementsProfile",
]
