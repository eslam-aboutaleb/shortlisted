"""Account-wide history deletion is one atomic candidate-owned operation."""

from app.domain.ports import AssistantThreadRepository


async def delete_history(repository: AssistantThreadRepository, candidate_id: str) -> int:
    return await repository.delete_all_for_candidate(candidate_id)
