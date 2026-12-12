"""Compose the existing planner from candidate-owned facts and prior answers."""

from collections.abc import Callable

from app.application.answers.generate import AnswerGenerationService
from app.application.answers.review import ReviewLoop
from app.application.answers.standing_facts import parse_description, slot_for_title
from app.application.answers.standing_rules import StandingRules
from app.application.answers.validate import TruthfulnessValidator
from app.application.application.planner import ApplicationPlanner, PreviousUserAnswer
from app.domain.candidate.career import CareerKnowledgeBase, FactOrigin
from app.domain.common.ids import CandidateId
from app.domain.job.job import Job
from app.domain.ports import LLMProvider, UnitOfWork
from app.domain.resume.selection import GeneralStrategy


async def build_owned_planner(
    *,
    uow: UnitOfWork,
    job: Job,
    candidate_id: CandidateId,
    llm: LLMProvider,
    review_loop: Callable[[CareerKnowledgeBase], ReviewLoop | None] | None = None,
) -> ApplicationPlanner:
    profile = await uow.repositories.candidate_profiles.get(candidate_id)
    facts = await uow.repositories.career_facts.list_for_candidate(candidate_id=candidate_id)
    previous = await uow.repositories.answers.list_recent_user_answers_for_company(
        candidate_id=candidate_id,
        company_normalized=job.company_normalized,
    )
    stated = {
        slot.key: parse_description(fact.description)[0]
        for fact in facts
        if fact.origin is FactOrigin.USER and (slot := slot_for_title(fact.title)) is not None
    }
    profile_location = (
        ", ".join(part for part in (profile.location_city, profile.location_country) if part)
        if profile is not None
        else ""
    )
    standing = StandingRules.from_record(
        location=stated.get("location", "") or profile_location,
        auto_consent_value=stated.get("auto_consent", ""),
    )
    knowledge = CareerKnowledgeBase(candidate_id=candidate_id, facts=tuple(facts), profile=profile)
    return ApplicationPlanner(
        answers=AnswerGenerationService(
            llm=llm,
            knowledge=knowledge,
            profile=profile,
            job_title=job.title,
            job_description=job.description,
            review_loop=review_loop(knowledge) if review_loop else None,
        ),
        validator=TruthfulnessValidator(llm, knowledge),
        resume_selection=GeneralStrategy(),
        standing=standing,
        previous_user_answers=tuple(
            PreviousUserAnswer(question=row.question_text, answer=row.value) for row in previous
        ),
    )
