"""Record the candidate's own statement without promoting it to CV-verified evidence."""

from dataclasses import dataclass

from app.domain.candidate.career import (
    CareerFact,
    EvidenceKind,
    EvidenceSpan,
    FactCategory,
    FactOrigin,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId
from app.domain.ports import UnitOfWork


@dataclass(frozen=True)
class ManualFact:
    category: FactCategory
    title: str
    statement: str
    organization: str | None = None


async def create_manual_fact(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    fact_id: FactId,
    authored: ManualFact,
) -> CareerFact:
    statement = authored.statement.strip()
    evidence = EvidenceSpan(
        source_id=f"user:{fact_id}",
        source_kind=EvidenceKind.USER_INPUT,
        start=0,
        end=len(statement),
        excerpt=statement,
    )
    if not evidence.contains(authored.title) or (
        authored.organization and not evidence.contains(authored.organization)
    ):
        raise PermanentError("The fact title and organization must be supported by your statement")
    fact = CareerFact(
        id=fact_id,
        candidate_id=candidate_id,
        category=authored.category,
        title=authored.title.strip(),
        organization=authored.organization,
        description=statement,
        origin=FactOrigin.USER,
        confidence=1.0,
        evidence=(evidence,),
        allowed_for_application=False,
    )
    await uow.repositories.career_facts.add(fact)
    await uow.commit()
    return fact
