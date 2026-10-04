"""The application state machine, persisted (spec §29).

The transition table is domain law; this adapter is the only
code that turns it into a write. It reads the application's
current status from the repository, asks the table for the
next status, and persists the result through the same
repository - so a status this machine reports is one the
table allowed, and a status the table forbids never reaches
the database.

The one exception is the final `SUBMITTED` write, which the
submission controller performs through the repository's
compare-and-set: that transition must check the submission
token atomically with the write, which no read-modify-write
through this machine can do.
"""

from __future__ import annotations

from dataclasses import replace

from app.domain.application.state_machine import (
    ApplicationEvent,
    next_status,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId
from app.domain.ports import (
    ApplicationRepository,
    ApplicationStatus,
    Event,
)


class ApplicationStateMachineAdapter:
    """`ApplicationStateMachine` over any `ApplicationRepository`.

    One implementation serves both the SQL and the in-memory
    repository, because the port - not the dialect - is the
    contract: read the record, apply the table, write it back.
    """

    def __init__(self, repository: ApplicationRepository) -> None:
        self._repository = repository

    async def transition(self, application_id: ApplicationId, event: Event) -> ApplicationStatus:
        """Apply `event`, or raise `PermanentError` and change nothing."""
        record = await self._repository.get_by_id(application_id)
        if record is None:
            raise PermanentError(
                "the application does not exist",
                details={"application_id": str(application_id)},
            )
        target = next_status(record.status, ApplicationEvent(event.value))
        await self._repository.update(replace(record, status=target))
        return target


__all__ = ["ApplicationStateMachineAdapter"]
