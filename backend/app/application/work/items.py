"""Read current work through an injected repository; events only trigger rereads."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.domain.common.errors import PermanentError
from app.domain.common.pagination import Cursor, clamp_page_size
from app.domain.common.text_norm import stable_hash
from app.domain.work import ActionableWorkItem, WorkContext, project_work_item


class WorkContextRepository(Protocol):
    async def snapshot(self, candidate_id: str) -> Sequence[WorkContext]: ...


@dataclass(frozen=True)
class WorkItemsPage:
    items: list[ActionableWorkItem]
    open_count: int
    has_more: bool
    next_cursor: str | None


async def list_open_work(
    *,
    repository: WorkContextRepository,
    candidate_id: str,
    cursor: str | None = None,
    limit: int = 50,
) -> WorkItemsPage:
    size = clamp_page_size(limit)
    binding = stable_hash(candidate_id + ":open-work-v1")[:24]
    position = Cursor.decode(cursor) if cursor else None
    identity = ""
    if position:
        prefix, _, identity = position.entity_id.partition("@")
        if prefix != binding or not identity or position.created_at.tzinfo is None:
            raise PermanentError("Invalid work cursor or different account/filter")
    contexts = await repository.snapshot(candidate_id)
    items = [
        item
        for context in contexts
        if context.candidate_id == candidate_id
        if (item := project_work_item(context)) is not None
    ]
    items = sorted(
        {item.id: item for item in items}.values(),
        key=lambda item: (item.created_at, item.id),
        reverse=True,
    )
    total = len(items)
    if position:
        items = [
            item for item in items if (item.created_at, item.id) < (position.created_at, identity)
        ]
    visible = items[:size]
    more = len(items) > size
    next_cursor = (
        Cursor(created_at=visible[-1].created_at, entity_id=binding + "@" + visible[-1].id).encode()
        if more
        else None
    )
    return WorkItemsPage(visible, total, more, next_cursor)
