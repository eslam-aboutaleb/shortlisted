"""Unit tests for the in-memory application repository.

This double is what the unit suite's application tests run against, so its
behaviour is load-bearing: where it disagrees with the SQL repository, a unit
test passes and an integration test fails. The properties pinned here are the
ones the SQL version must also satisfy (spec §45, §44):

* a duplicate idempotency key is rejected, including when the first create has
  not committed yet — two creates of one key inside a transaction must not both
  land;
* the double-submit guard needs both the expected status *and* the token, and
  updates nothing when either is wrong;
* `submitted_at` is the confirmation's own timestamp, not a clock read, so a
  test here sees the same value a test against Postgres would;
* listing is candidate-scoped, newest first, and a cursor does not shift under
  a row created between two pages.

Everything runs on `MemorySession`, so no database is involved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.application.state_machine import ApplicationStatus
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.domain.ports import ApplicationRecord, OperationMode
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.application import (
    InMemoryApplicationRepository,
)

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
OTHER = CandidateId("candidate-2")
NOW = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def session() -> MemorySession:
    return MemorySession()


@pytest.fixture
def repo(session: MemorySession) -> InMemoryApplicationRepository:
    return InMemoryApplicationRepository(session)


def _record(
    *,
    application_id: str = "app-1",
    candidate_id: CandidateId = CANDIDATE,
    idempotency_key: str = "key-1",
    status: ApplicationStatus = ApplicationStatus.PREPARING,
    token: str = "token-1",
    created_at: datetime = NOW,
) -> ApplicationRecord:
    return ApplicationRecord(
        id=ApplicationId(application_id),
        candidate_id=candidate_id,
        job_id=JobId("job-1"),
        status=status,
        mode=OperationMode.PREPARE_ONLY,
        idempotency_key=idempotency_key,
        attempt=1,
        submission_token=token,
        created_at=created_at,
        updated_at=created_at,
    )


async def _commit(session: MemorySession, *records: ApplicationRecord) -> None:
    for record in records:
        session.stage("applications", _row_of(record))
    await session.commit()


def _row_of(record: ApplicationRecord) -> dict:
    return {
        "id": str(record.id),
        "candidate_id": str(record.candidate_id),
        "job_id": str(record.job_id),
        "status": record.status.value,
        "mode": record.mode.value,
        "idempotency_key": record.idempotency_key,
        "attempt": record.attempt,
        "submission_token": record.submission_token,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "blocked_reason": record.blocked_reason,
    }


class TestCreate:
    async def test_a_created_record_can_be_read_back(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await repo.create(_record())
        await session.commit()

        found = await repo.get(ApplicationId("app-1"), candidate_id=CANDIDATE)

        assert found is not None
        assert found.job_id == JobId("job-1")

    async def test_a_duplicate_idempotency_key_is_rejected(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record())

        with pytest.raises(PermanentError):
            await repo.create(_record(application_id="app-2"))

    async def test_a_duplicate_within_one_transaction_is_rejected(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        """The first create has not committed, but it already occupies the key
        inside its own transaction."""
        await repo.create(_record(application_id="app-1"))

        with pytest.raises(PermanentError):
            await repo.create(_record(application_id="app-2"))

    async def test_a_different_key_is_fine(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record(idempotency_key="key-1"))

        await repo.create(_record(application_id="app-2", idempotency_key="key-2"))

        assert len(session.committed_rows("applications")) == 1


class TestIdempotencyLookup:
    async def test_a_committed_key_is_found(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record())

        found = await repo.get_by_idempotency_key(
            candidate_id=CANDIDATE, idempotency_key="key-1"
        )

        assert found is not None
        assert found.id == ApplicationId("app-1")

    async def test_a_staged_key_is_found_within_its_own_transaction(
        self, repo: InMemoryApplicationRepository
    ) -> None:
        """A replayed prepare must see the first attempt's row before it commits."""
        await repo.create(_record())

        found = await repo.get_by_idempotency_key(
            candidate_id=CANDIDATE, idempotency_key="key-1"
        )

        assert found is not None

    async def test_another_candidates_key_is_not_found(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        """The dedup key is scoped to the candidate who used it."""
        await _commit(session, _record())

        found = await repo.get_by_idempotency_key(
            candidate_id=OTHER, idempotency_key="key-1"
        )

        assert found is None

    async def test_an_unknown_key_is_none(
        self, repo: InMemoryApplicationRepository
    ) -> None:
        assert (
            await repo.get_by_idempotency_key(
                candidate_id=CANDIDATE, idempotency_key="nope"
            )
            is None
        )


class TestUpdate:
    async def test_an_updated_record_is_returned(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record())
        moved = _record(status=ApplicationStatus.READY_FOR_REVIEW)

        await repo.update(moved)

        found = await repo.get(ApplicationId("app-1"), candidate_id=CANDIDATE)
        assert found is not None
        assert found.status == ApplicationStatus.READY_FOR_REVIEW

    async def test_updating_a_missing_record_is_refused(
        self, repo: InMemoryApplicationRepository
    ) -> None:
        with pytest.raises(PermanentError, match="does not exist"):
            await repo.update(_record(application_id="missing"))


class TestCompareAndSetSubmitted:
    async def _prepared(self, session: MemorySession) -> None:
        await _commit(
            session,
            _record(status=ApplicationStatus.READY_FOR_REVIEW, token="token-1"),
        )

    async def test_the_expected_status_and_token_win_the_row(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await self._prepared(session)

        won = await repo.compare_and_set_submitted(
            ApplicationId("app-1"),
            expected_status=ApplicationStatus.READY_FOR_REVIEW,
            submission_token="token-1",
        )

        assert won is True

    async def test_a_wrong_token_updates_nothing(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        """The token is the second half of the double-submit guard."""
        await self._prepared(session)

        won = await repo.compare_and_set_submitted(
            ApplicationId("app-1"),
            expected_status=ApplicationStatus.READY_FOR_REVIEW,
            submission_token="token-wrong",
        )

        assert won is False

    async def test_an_unexpected_status_updates_nothing(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await self._prepared(session)

        won = await repo.compare_and_set_submitted(
            ApplicationId("app-1"),
            expected_status=ApplicationStatus.PREPARING,
            submission_token="token-1",
        )

        assert won is False

    async def test_a_missing_application_updates_nothing(
        self, repo: InMemoryApplicationRepository
    ) -> None:
        won = await repo.compare_and_set_submitted(
            ApplicationId("missing"),
            expected_status=ApplicationStatus.READY_FOR_REVIEW,
            submission_token="token-1",
        )

        assert won is False

    async def test_submitted_at_is_the_confirmations_own_timestamp(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        """Not a clock read: the value the ATS reported is the value stored."""
        await self._prepared(session)
        captured = NOW + timedelta(hours=3)

        await repo.compare_and_set_submitted(
            ApplicationId("app-1"),
            expected_status=ApplicationStatus.READY_FOR_REVIEW,
            submission_token="token-1",
            confirmation={
                "url": "https://ats.example.test/confirm/1",
                # The evidence carries an ISO timestamp, not a datetime.
                "captured_at": captured.isoformat(),
            },
        )

        rows = session.committed_rows("applications")
        assert rows[0]["submitted_at"] == captured

    async def test_the_confirmation_is_recorded_for_the_review_screen(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await self._prepared(session)

        await repo.compare_and_set_submitted(
            ApplicationId("app-1"),
            expected_status=ApplicationStatus.READY_FOR_REVIEW,
            submission_token="token-1",
            confirmation={"url": "https://ats.example.test/confirm/1"},
        )

        rows = session.committed_rows("applications")
        assert rows[0]["confirmation_reference"] == "https://ats.example.test/confirm/1"


class TestAttempts:
    async def test_an_attempt_increments_and_records_the_reason(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record())

        attempt = await repo.append_attempt(ApplicationId("app-1"), reason="timeout")

        assert attempt == 2
        rows = session.committed_rows("applications")
        assert rows[0]["error"] == "timeout"

    async def test_appending_to_a_missing_record_is_refused(
        self, repo: InMemoryApplicationRepository
    ) -> None:
        with pytest.raises(PermanentError, match="does not exist"):
            await repo.append_attempt(ApplicationId("missing"), reason="timeout")


class TestFailureEvidence:
    async def test_evidence_is_written_onto_the_row(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record())

        await repo.record_failure_evidence(
            ApplicationId("app-1"),
            evidence={"screenshot": "screenshots/1.png"},
            error="ats_login_wall",
        )

        rows = session.committed_rows("applications")
        assert rows[0]["error"] == "ats_login_wall"
        assert rows[0]["failure_evidence"] == {"screenshot": "screenshots/1.png"}

    async def test_evidence_for_a_missing_row_is_a_no_op(
        self, repo: InMemoryApplicationRepository
    ) -> None:
        """Recording evidence must never raise on a row that is already gone."""
        await repo.record_failure_evidence(
            ApplicationId("missing"), evidence={}, error="gone"
        )


class TestListByStatus:
    async def test_only_this_candidates_rows_are_listed(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(
            session,
            _record(application_id="app-1"),
            _record(application_id="app-2", candidate_id=OTHER),
        )

        page = await repo.list_by_status(candidate_id=CANDIDATE)

        assert [record.id for record in page.items] == [ApplicationId("app-1")]

    async def test_rows_come_back_newest_first(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(
            session,
            _record(application_id="older", created_at=NOW - timedelta(days=2)),
            _record(application_id="newer", created_at=NOW),
        )

        page = await repo.list_by_status(candidate_id=CANDIDATE)

        assert [record.id for record in page.items] == [
            ApplicationId("newer"),
            ApplicationId("older"),
        ]

    async def test_a_status_filter_is_honoured(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(
            session,
            _record(application_id="app-1", status=ApplicationStatus.PREPARING),
            _record(application_id="app-2", status=ApplicationStatus.SUBMITTED),
        )

        page = await repo.list_by_status(
            candidate_id=CANDIDATE, status=ApplicationStatus.SUBMITTED
        )

        assert [record.id for record in page.items] == [ApplicationId("app-2")]

    async def test_a_short_page_reports_no_more(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(session, _record())

        page = await repo.list_by_status(candidate_id=CANDIDATE, limit=50)

        assert page.has_more is False
        assert page.next_cursor is None

    async def test_a_full_page_offers_a_cursor(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        await _commit(
            session, _record(application_id="app-1"), _record(application_id="app-2")
        )

        page = await repo.list_by_status(candidate_id=CANDIDATE, limit=1)

        assert page.has_more is True
        assert page.next_cursor, "a second page needs a cursor to read from"

    async def test_the_cursor_does_not_repeat_the_last_row(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        """Paging must not hand the same application out twice."""
        from app.infrastructure.db.repositories.in_memory.application import Cursor

        await _commit(
            session,
            _record(application_id="app-1", created_at=NOW),
            _record(application_id="app-2", created_at=NOW - timedelta(days=1)),
        )
        first = await repo.list_by_status(candidate_id=CANDIDATE, limit=1)

        second = await repo.list_by_status(
            candidate_id=CANDIDATE, cursor=Cursor.decode(first.next_cursor), limit=1
        )

        assert [record.id for record in first.items] == [ApplicationId("app-1")]
        assert [record.id for record in second.items] == [ApplicationId("app-2")]

    async def test_a_row_created_after_the_first_page_does_not_shift_the_window(
        self, repo: InMemoryApplicationRepository, session: MemorySession
    ) -> None:
        """The cursor is positional, so an application created between two
        pages cannot displace the row the second page was going to read."""
        from app.infrastructure.db.repositories.in_memory.application import Cursor

        await _commit(
            session,
            _record(application_id="app-1", created_at=NOW),
            _record(application_id="app-3", created_at=NOW - timedelta(days=2)),
        )
        first = await repo.list_by_status(candidate_id=CANDIDATE, limit=1)

        # Something newer arrives between the two reads.
        await _commit(
            session,
            _record(
                application_id="app-2",
                created_at=NOW + timedelta(days=1),
                idempotency_key="key-2",
            ),
        )
        second = await repo.list_by_status(
            candidate_id=CANDIDATE, cursor=Cursor.decode(first.next_cursor), limit=1
        )

        assert [record.id for record in second.items] == [ApplicationId("app-3")]
