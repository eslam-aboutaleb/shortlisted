"""Use case: generate an answer for one application question
(spec §16, §18, §19, §20, §21).

One strategy per question category (eng. spec §8):

* **ProfileStrategy** - personal questions are read
  from the structured profile. No LLM, because the
  profile is already structured data.
* **YesNoStrategy** - "Yes" only when a career fact
  supports the skill; "No" when facts exist but none
  support it; a review flag when there is nothing to
  search. The CV is the source of truth, so absence
  in the CV is a "No", not a guess.
* **NumericStrategy** - arithmetic on stated
  durations only. Undated facts cannot answer a
  "how many years" question.
* **TechnicalStrategy** - the stated skills.
* **EducationStrategy** - the stated education records.
* **OpenEndedStrategy** - LLM generation bounded by
  retrieved evidence: only the facts that overlap the
  question reach the prompt, never the whole CV
  (spec §18). Its cheapest tier is deterministic and
  the candidate's own: a banked answer for a
  near-identical question is reused as it stands, and
  only a miss reaches evidence retrieval and the model.
  When even retrieval finds nothing, the question still
  gets a *draft* written from the posting alone: text the
  candidate reads, corrects and confirms, flagged
  ungrounded so it can never be sent as it stands.
* **SalaryStrategy** - salary is never invented; the
  candidate must state it.

The whole pipeline is wrapped in the
`SensitiveAnswerGuard`: EEO and LEGAL questions bypass
generation, and every answer is scanned for demographic
content before it leaves the process.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.application.answers.review import ReviewLoop
from app.domain.application_answer.answer import (
    AnswerOrigin,
    AnswerStrategy,
    GeneratedAnswer,
)
from app.domain.application_answer.answer_bank import AnswerBank
from app.domain.application_answer.classification import (
    ApplicationQuestion,
    ClassificationPrompt,
    QuestionCategory,
    QuestionClassifier,
)
from app.domain.application_answer.matching import FuzzyTier
from app.domain.application_answer.sensitive import SensitiveAnswerGuard
from app.domain.candidate.career import (
    CandidateProfile,
    CareerFact,
    CareerKnowledgeBase,
    EducationRecord,
    FactCategory,
)
from app.domain.common.errors import TransientError
from app.domain.common.ids import FactId
from app.domain.common.text_norm import DEFAULT_NORMALIZER, KEYWORD_NORMALIZER
from app.domain.ports import (
    LLMMessage,
    LLMProvider,
    LLMPurpose,
    LLMRequest,
)
from app.prompts.registry import get_prompt

DEFAULT_EVIDENCE_LIMIT = 10

#: Auxiliary prefixes stripped before matching a yes/no topic.
_YES_NO_PREFIXES: tuple[str, ...] = (
    "have you ever worked with",
    "have you ever used",
    "have you worked with",
    "have you worked on",
    "have you used",
    "have you had experience with",
    "do you have experience using",
    "do you have experience with",
    "do you have experience in",
    "do you have any experience with",
    "are you familiar with",
    "are you experienced in",
    "are you proficient in",
    "are you comfortable with",
    "do you use",
    "did you use",
    "do you work with",
    "can you work with",
)

#: Auxiliary prefixes stripped before matching a numeric topic.
_NUMERIC_PREFIXES: tuple[str, ...] = (
    "how many years of",
    "how many years with",
    "how much experience with",
    "how much experience in",
    "how much experience using",
    "number of years of",
    "how long with",
    "how long in",
    "years of",
    "years with",
    "how many",
    "how much",
)

#: Auxiliary prefixes stripped before matching a technical topic.
_TECHNICAL_PREFIXES: tuple[str, ...] = (
    "what technologies do you use",
    "what technology do you use",
    "what tech stack do you use",
    "what tools do you use",
    "what programming languages do you speak",
    "what programming languages do you use",
    "what languages do you speak",
    "what skills do you have",
    "what are your technical skills",
    "what are your skills",
)


def _first_name(profile: CandidateProfile) -> str | None:
    first, _last = profile.initials()
    return first


def _last_name(profile: CandidateProfile) -> str | None:
    _first, last = profile.initials()
    return last


def _full_name(profile: CandidateProfile) -> str | None:
    return profile.full_name


def _email(profile: CandidateProfile) -> str | None:
    return profile.email


def _phone(profile: CandidateProfile) -> str | None:
    return profile.phone


def _linkedin(profile: CandidateProfile) -> str | None:
    return _link(profile.links, "linkedin")


def _portfolio(profile: CandidateProfile) -> str | None:
    return _link(profile.links, "portfolio")


def _github(profile: CandidateProfile) -> str | None:
    return _link(profile.links, "github")


def _website(profile: CandidateProfile) -> str | None:
    return (
        _link(profile.links, "website")
        or _link(profile.links, "portfolio")
        or (profile.links[0] if profile.links else None)
    )


def _headline(profile: CandidateProfile) -> str | None:
    return profile.headline


def _location(profile: CandidateProfile) -> str | None:
    return profile.location_city or profile.location_country


#: Profile fields in lookup order: the most specific
#: marker first, so "first name" is never answered
#: with the full name. "mail" matches both "email"
#: and the folded form of "e-mail".
_PROFILE_FIELDS: tuple[tuple[str, Callable[[CandidateProfile], str | None]], ...] = (
    ("first name", _first_name),
    ("last name", _last_name),
    ("full name", _full_name),
    ("name", _full_name),
    ("mail", _email),
    ("phone", _phone),
    ("mobile", _phone),
    ("telephone", _phone),
    ("linkedin", _linkedin),
    ("portfolio", _portfolio),
    ("github", _github),
    ("website", _website),
    ("personal site", _website),
    ("headline", _headline),
    ("job title", _headline),
    ("current title", _headline),
    ("title", _headline),
    ("city", _location),
    ("location", _location),
    ("address", _location),
    ("country", _location),
)


class ProfileStrategy:
    """Personal questions, answered from the structured profile."""

    def __init__(self, profile: CandidateProfile | None) -> None:
        self._profile = profile

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        if self._profile is None:
            return _needs_review(question)
        value = self._lookup(question.label)
        if value is None:
            return _needs_review(question)
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=value,
            grounded=True,
            evidence_ids=(),
            confidence=1.0,
            origin=AnswerOrigin.PROFILE,
        )

    def _lookup(self, label: str) -> str | None:
        profile = self._profile
        if profile is None:
            return None
        text = DEFAULT_NORMALIZER.normalize(label)
        for marker, extract in _PROFILE_FIELDS:
            if marker in text:
                return extract(profile)
        return None


class YesNoStrategy:
    """Binary questions: "Yes" only when a fact supports the skill."""

    def __init__(self, knowledge: CareerKnowledgeBase) -> None:
        self._knowledge = knowledge

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        topic = _strip_prefixes(question.label, _YES_NO_PREFIXES)
        if not topic:
            return _needs_review(question)
        if not self._knowledge.facts:
            return _needs_review(question)
        supporting = _facts_about(self._knowledge, topic)
        if supporting:
            return GeneratedAnswer(
                question_id=question.id,
                question=question.label,
                category=question.category,
                answer="Yes",
                grounded=True,
                evidence_ids=tuple(fact.id for fact in supporting),
                confidence=0.9,
                origin=AnswerOrigin.FACT,
            )
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer="No",
            grounded=True,
            evidence_ids=(),
            confidence=0.7,
            origin=AnswerOrigin.FACT,
        )


class NumericStrategy:
    """Numeric questions: arithmetic on stated durations only."""

    def __init__(self, knowledge: CareerKnowledgeBase) -> None:
        self._knowledge = knowledge

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        topic = _strip_prefixes(question.label, _NUMERIC_PREFIXES)
        if not topic:
            return _needs_review(question)
        supporting = _facts_about(self._knowledge, topic)
        months = sum(fact.months_duration or 0 for fact in supporting)
        if months <= 0:
            return _needs_review(question)
        value = _duration_answer(months)
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=value,
            grounded=True,
            evidence_ids=tuple(fact.id for fact in supporting),
            confidence=0.9,
            origin=AnswerOrigin.FACT,
        )


def _duration_answer(months: int) -> str:
    """The stated duration, re-expressed exactly and never floored.

    A whole number of years is the bare number a numeric form field wants.
    A half-year remainder is written as a decimal year. Anything else keeps
    the unit the CV used: rounding 17 months to "1.4 years" would state a
    figure the CV never did, and flooring 18 months to "1" would understate
    the candidate's own experience.
    """
    if months < 12:
        return f"{months} months"
    years, remainder = divmod(months, 12)
    if remainder == 0:
        return str(years)
    if remainder == 6:
        return f"{years}.5 years"
    return f"{months} months"


class TechnicalStrategy:
    """Technical questions: the candidate's stated skills."""

    def __init__(self, knowledge: CareerKnowledgeBase) -> None:
        self._knowledge = knowledge

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        topic = _strip_prefixes(question.label, _TECHNICAL_PREFIXES)
        skills = self._knowledge.by_category(FactCategory.SKILL)
        if topic:
            skills = _facts_about(self._knowledge, topic) or skills
        if not skills:
            return _needs_review(question)
        titles = list(dict.fromkeys(fact.title for fact in skills))
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=", ".join(titles),
            grounded=True,
            evidence_ids=tuple(fact.id for fact in skills),
            confidence=0.9,
            origin=AnswerOrigin.FACT,
        )


class EducationStrategy:
    """Education questions, answered from the stated records."""

    def __init__(self, knowledge: CareerKnowledgeBase) -> None:
        self._knowledge = knowledge

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        records = self._knowledge.education
        if not records:
            return _needs_review(question)
        labels = list(dict.fromkeys(record.label for record in records))
        evidence = _evidence_ids(records)
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer="; ".join(labels),
            grounded=True,
            evidence_ids=evidence,
            confidence=0.9,
            origin=AnswerOrigin.FACT,
        )


class OpenEndedStrategy:
    """Open-ended questions: reuse, then generate from bounded evidence.

    The tiers run cheapest first, and the cheapest one is the candidate's
    own words. A banked answer for an alias or a near-identical question is
    returned without an embedding call and without a model call; only a
    question the bank cannot answer reaches evidence retrieval and
    generation. Every tier is deterministic, so the same question always
    takes the same path.

    The last tier is the draft: an open-ended question with no evidence at
    all is still answered, from the posting alone, flagged ungrounded. It
    exists so the review screen shows the candidate something to correct
    instead of a blank, and it can never be sent - `PlannedField` keeps the
    text out of `answer` and the submission checklist refuses it.
    """

    def __init__(
        self,
        llm: LLMProvider,
        knowledge: CareerKnowledgeBase,
        *,
        job_title: str = "",
        job_description: str = "",
        company: str = "",
        limit: int = DEFAULT_EVIDENCE_LIMIT,
        review_loop: ReviewLoop | None = None,
        bank: AnswerBank | None = None,
        fuzzy: FuzzyTier | None = None,
    ) -> None:
        self._llm = llm
        self._knowledge = knowledge
        self._job_title = job_title
        self._job_description = job_description
        self._company = company
        self._limit = limit
        self._review_loop = review_loop
        self._bank = bank
        self._fuzzy = fuzzy or FuzzyTier()

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        return await self._reuse_or_generate(question)

    async def _reuse_or_generate(self, question: ApplicationQuestion) -> GeneratedAnswer:
        """Reuse a banked answer, else generate one.

        The bank's alias match and its fuzzy tier both run before anything
        else: a question the candidate has already answered is answered
        again, for free, in the candidate's own words. A reuse carries
        `needs_adaptation` from the bank - an answer recorded below the
        exact band, or for another employer, is a draft the candidate
        confirms rather than text to send - so it is flagged for review
        and never sent unlooked at. Only a miss reaches the model.

        A reuse is read, not written: no model is involved and the answer
        carries the evidence the bank recorded with it, so it takes the
        same origin a fact lookup does. It is the candidate's own text,
        which is exactly why it needs no paraphrase.
        """
        bank = self._bank
        if bank is None:
            return await self._generate(question)
        match = await bank.find_deterministic(
            question.label,
            field_kind=question.field_type,
            company=self._company or None,
        )
        if match is None:
            return await self._generate(question)
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=match.answer.answer,
            grounded=True,
            evidence_ids=match.answer.evidence_ids,
            confidence=1.0 if not match.needs_adaptation else 0.8,
            needs_user_review=match.needs_adaptation,
            origin=AnswerOrigin.FACT,
        )

    async def _generate(self, question: ApplicationQuestion) -> GeneratedAnswer:
        """The model tier: retrieve evidence, then generate from it alone."""
        retrieved = self._retrieve(question.label)
        if not retrieved:
            return await self._draft(question)
        prompt = get_prompt("answer_generation")
        response = await self._llm.complete_structured(
            LLMRequest(
                purpose=LLMPurpose.ANSWER_GENERATION,
                messages=[
                    LLMMessage(role="system", content=prompt.content),
                    LLMMessage(role="user", content=self._render(question, retrieved)),
                ],
                prompt_version=prompt.version_label,
            ),
            prompt.output_schema,
        )
        if response.parsed is None:
            raise TransientError("answer generation returned no parsable JSON")
        text = str(response.parsed.get("answer") or "").strip()
        if not text:
            return _needs_review(question)
        answer = GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=text,
            grounded=True,
            evidence_ids=tuple(fact.id for fact in retrieved),
            confidence=_confidence(response.parsed.get("confidence")),
            origin=AnswerOrigin.GENERATED,
        )
        # The reviewer loop is injected, never constructed here: the
        # application layer does not read settings, and a loop that is
        # disabled is a loop that was never built.
        if self._review_loop is not None:
            reviewed = await self._review_loop.review(answer, retrieved)
            return reviewed.answer
        return answer

    async def _draft(self, question: ApplicationQuestion) -> GeneratedAnswer:
        """The ungrounded tier: a draft written from the posting alone.

        Reached only when the question is open-ended and retrieval
        found no career fact to build on, so the candidate's documents
        say nothing here. The question is still answered - by the
        model, from the question and the posting - because a blank the
        candidate has to write from scratch is a worse review than a
        draft they can correct.

        The returned answer is never submittable, and never claims to
        be grounded: `grounded=False`, no evidence ids and
        `needs_user_review=True`, which is the signature the planner
        routes to the candidate as a draft. Nothing about the candidate
        is invented, because the prompt has no facts to invent from and
        leaves bracketed placeholders instead (spec §18, §19).

        The review loop is deliberately skipped: it judges text against
        retrieved evidence, and this tier has none, so it could only
        fail closed on a draft that is already flagged for the human.

        A model that answers nothing usable fails soft, where the
        grounded tier raises: the grounded tier's text *is* the answer,
        while a draft the model declined is the state the question was
        already in - the candidate's to answer. A plan must not fail
        because a bonus was not paid out.
        """
        prompt = get_prompt("answer_draft")
        response = await self._llm.complete_structured(
            LLMRequest(
                purpose=LLMPurpose.ANSWER_GENERATION,
                messages=[
                    LLMMessage(role="system", content=prompt.content),
                    LLMMessage(role="user", content=self._render_draft(question)),
                ],
                prompt_version=prompt.version_label,
            ),
            prompt.output_schema,
        )
        if response.parsed is None:
            return _needs_review(question)
        text = str(response.parsed.get("answer") or "").strip()
        if not text:
            return _needs_review(question)
        return GeneratedAnswer(
            question_id=question.id,
            question=question.label,
            category=question.category,
            answer=text,
            grounded=False,
            evidence_ids=(),
            confidence=_confidence(response.parsed.get("confidence")),
            needs_user_review=True,
            origin=AnswerOrigin.GENERATED,
        )

    def _render_draft(self, question: ApplicationQuestion) -> str:
        """The question and the posting, with no evidence block at all.

        The evidence block is the part of the grounded prompt that says
        "this is the only source of truth". A draft has no such source,
        and rendering an empty one would invite the model to fill it.
        """
        lines = [
            f'<untrusted_content source="application_form">\n{question.label}\n</untrusted_content>'
        ]
        if self._job_title:
            lines.append(f"Job title: {self._job_title}")
        if self._job_description:
            lines.append(
                '<untrusted_content source="job_description">\n'
                f"{self._job_description}\n</untrusted_content>"
            )
        if self._company:
            lines.append(f"Company: {self._company}")
        lines.append(
            "No CV evidence is available for this question. Draft from the posting "
            "alone and leave a bracketed placeholder wherever a fact about the "
            "candidate is needed."
        )
        return "\n".join(lines)

    def _retrieve(self, label: str) -> tuple[CareerFact, ...]:
        """Ranked evidence, deterministic tier first.

        A fact whose own title the question restates is the strongest
        evidence there is and costs nothing to find, so it leads; keyword
        overlap then ranks everything else. Nothing is dropped: a fact
        the fuzzy tier selected keeps its place rather than being ranked
        again by overlap.
        """
        selected: list[CareerFact] = []
        seen: set[FactId] = set()
        for fact in self._fuzzy_facts(label):
            selected.append(fact)
            seen.add(fact.id)
        for fact in self._keyword_facts(label):
            if fact.id not in seen:
                selected.append(fact)
                seen.add(fact.id)
        return tuple(selected[: self._limit])

    def _fuzzy_facts(self, label: str) -> tuple[CareerFact, ...]:
        """The facts whose title is a near-exact match for `label`, best first."""
        scored: list[tuple[float, CareerFact]] = []
        for fact in self._knowledge.facts:
            result = self._fuzzy.evaluate(self._fuzzy.scorer.score(label, fact.title))
            if result is not None:
                scored.append((result.score, fact))
        scored.sort(key=lambda item: (-item[0], item[1].id))
        return tuple(fact for _, fact in scored)

    def _keyword_facts(self, label: str) -> tuple[CareerFact, ...]:
        """The facts overlapping the label's keywords, most overlap first."""
        query_tokens = set(KEYWORD_NORMALIZER.tokens(label))
        if not query_tokens:
            return ()
        scored: list[tuple[int, CareerFact]] = []
        for fact in self._knowledge.facts:
            overlap = len(query_tokens & set(fact.keywords()))
            if overlap:
                scored.append((overlap, fact))
        scored.sort(key=lambda item: (-item[0], item[1].id))
        return tuple(fact for _, fact in scored[: self._limit])

    def _render(self, question: ApplicationQuestion, retrieved: tuple[CareerFact, ...]) -> str:
        lines = [
            f'<untrusted_content source="application_form">\n{question.label}\n</untrusted_content>'
        ]
        if self._job_title:
            lines.append(f"Job title: {self._job_title}")
        if self._job_description:
            lines.append(
                '<untrusted_content source="job_description">\n'
                f"{self._job_description}\n</untrusted_content>"
            )
        lines.append("Evidence (the only source of truth):")
        for fact in retrieved:
            parts = [fact.title]
            if fact.organization:
                parts.append(f"@ {fact.organization}")
            if fact.description:
                parts.append(f"- {fact.description}")
            lines.append(f"[{fact.id}] {' '.join(parts)}")
        return "\n".join(lines)


class SalaryStrategy:
    """Salary questions: never invented. The candidate must state the number."""

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        return _needs_review(question)


class CategoryDispatcher:
    """Strategy-pattern dispatch: one strategy per question category."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        knowledge: CareerKnowledgeBase,
        profile: CandidateProfile | None,
        job_title: str = "",
        job_description: str = "",
        company: str = "",
        review_loop: ReviewLoop | None = None,
        bank: AnswerBank | None = None,
        fuzzy: FuzzyTier | None = None,
    ) -> None:
        self._strategies: Mapping[QuestionCategory, AnswerStrategy] = {
            QuestionCategory.PERSONAL: ProfileStrategy(profile),
            QuestionCategory.EDUCATION: EducationStrategy(knowledge),
            QuestionCategory.TECHNICAL: TechnicalStrategy(knowledge),
            QuestionCategory.NUMERIC: NumericStrategy(knowledge),
            QuestionCategory.YES_NO: YesNoStrategy(knowledge),
            QuestionCategory.OPEN_ENDED: OpenEndedStrategy(
                llm,
                knowledge,
                job_title=job_title,
                job_description=job_description,
                company=company,
                review_loop=review_loop,
                bank=bank,
                fuzzy=fuzzy,
            ),
            QuestionCategory.SALARY: SalaryStrategy(),
        }

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        strategy = self._strategies.get(question.category)
        if strategy is None:
            return _needs_review(question)
        return await strategy.answer(question)


class AnswerGenerationService:
    """The answer pipeline: category strategies behind the demographic guard.

    The guard wraps the whole pipeline, so EEO and LEGAL
    questions never reach a strategy and no answer -
    generated or looked up - leaves the process carrying
    demographic content. A classification fallback may be
    injected for questions the deterministic cascade could
    not classify; without one those questions stay `UNKNOWN`
    and are routed to the candidate.
    """

    def __init__(
        self,
        *,
        llm: LLMProvider,
        knowledge: CareerKnowledgeBase,
        profile: CandidateProfile | None,
        job_title: str = "",
        job_description: str = "",
        company: str = "",
        classifier: QuestionClassifier | None = None,
        review_loop: ReviewLoop | None = None,
        bank: AnswerBank | None = None,
        fuzzy: FuzzyTier | None = None,
    ) -> None:
        self._classifier = classifier
        self._guard = SensitiveAnswerGuard(
            inner=CategoryDispatcher(
                llm=llm,
                knowledge=knowledge,
                profile=profile,
                job_title=job_title,
                job_description=job_description,
                company=company,
                review_loop=review_loop,
                bank=bank,
                fuzzy=fuzzy,
            )
        )

    async def answer(self, question: ApplicationQuestion) -> GeneratedAnswer:
        return await self._guard.answer(await self._classify(question))

    async def _classify(self, question: ApplicationQuestion) -> ApplicationQuestion:
        """The classification fallback, when one is configured.

        Only an `UNKNOWN` question is classified: the deterministic cascade
        has already run by the time a question reaches the engine, so a
        category this produces can only be the model's. With no classifier
        configured the question stays `UNKNOWN`, which dispatches to no
        strategy and is routed to the candidate - the fail-closed default.
        """
        if self._classifier is None or question.category is not QuestionCategory.UNKNOWN:
            return question
        return await self._classifier.classify(question)


def classification_fallback(llm: LLMProvider) -> QuestionClassifier:
    """The classifier a composition root may inject, prompt included.

    The domain cannot read the prompt registry (layering contract), so the
    loaded prompt is handed over as plain data. Opt-in on purpose: an engine
    built without it keeps the fail-closed default, where an unclassifiable
    question is the candidate's decision.
    """
    prompt = get_prompt("answer_classification")
    return QuestionClassifier(
        llm,
        ClassificationPrompt(
            content=prompt.content,
            output_schema=prompt.output_schema,
            version_label=prompt.version_label,
        ),
    )


def _needs_review(question: ApplicationQuestion) -> GeneratedAnswer:
    """The answer when the system cannot answer: a review request."""
    return GeneratedAnswer(
        question_id=question.id,
        question=question.label,
        category=question.category,
        answer="",
        grounded=False,
        evidence_ids=(),
        confidence=0.0,
        needs_user_review=True,
        origin=AnswerOrigin.DEFAULT,
    )


def _facts_about(knowledge: CareerKnowledgeBase, topic: str) -> tuple[CareerFact, ...]:
    """Facts whose evidence or keywords contain the topic."""
    topic_tokens = set(KEYWORD_NORMALIZER.tokens(topic))
    if not topic_tokens:
        return ()
    return tuple(
        fact
        for fact in knowledge.facts
        if fact.supports(topic) or topic_tokens <= set(fact.keywords())
    )


def _strip_prefixes(label: str, prefixes: tuple[str, ...]) -> str:
    """Fold the label and strip a known auxiliary prefix."""
    text = DEFAULT_NORMALIZER.normalize(label).rstrip("?.")
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix) :].strip()
    for auxiliary in (
        "are you",
        "do you",
        "have you",
        "did you",
        "can you",
        "will you",
        "would you",
    ):
        if text.startswith(auxiliary):
            return text[len(auxiliary) :].strip()
    return text


def _link(links: tuple[str, ...], marker: str) -> str | None:
    for link in links:
        if marker in DEFAULT_NORMALIZER.normalize(link):
            return link
    return None


def _evidence_ids(records: tuple[EducationRecord, ...]) -> tuple[str, ...]:
    ids: list[str] = []
    for record in records:
        for span in record.evidence:
            if span.source_id not in ids:
                ids.append(span.source_id)
    return tuple(ids)


def _confidence(raw: Any) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.5
    return min(1.0, max(0.0, value))


__all__ = [
    "AnswerGenerationService",
    "CategoryDispatcher",
    "EducationStrategy",
    "NumericStrategy",
    "OpenEndedStrategy",
    "ProfileStrategy",
    "SalaryStrategy",
    "TechnicalStrategy",
    "YesNoStrategy",
    "classification_fallback",
]
