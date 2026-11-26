"""Only persisted interventions become global actions; ordinary activity stays quiet."""

from datetime import UTC, datetime

import pytest

from app.domain.work import WorkContext, project_work_item

NOW = datetime(2026, 10, 27, tzinfo=UTC)


def context(**patch):
    return WorkContext(
        **{
            "candidate_id": "owned",
            "application_id": "app-1",
            "job_id": "job-1",
            "status": "PREPARING",
            "mode": "REVIEW_AND_SUBMIT",
            "observed_at": NOW,
            "company": "Employer",
            "job_title": "Engineer",
            **patch,
        }
    )


@pytest.mark.parametrize(
    "status",
    [
        "DISCOVERED",
        "PLANNING",
        "PREPARING",
        "SUBMITTING",
        "DRY_RUN_COMPLETED",
        "USER_DECLINED",
        "SKIPPED",
        "REJECTED",
    ],
)
def test_routine_activity_does_not_notify(status):
    assert project_work_item(context(status=status)) is None


@pytest.mark.parametrize(
    ("patch", "kind", "path"),
    [
        ({"unanswered_fields": ("notice",)}, "NEEDS_ANSWER", "/review?field_id=notice"),
        (
            {"checkpoint_phase": "PAUSED", "interrupt_reason": "OTP_REQUIRED"},
            "REQUIRES_BROWSER_TAKEOVER",
            "/browser",
        ),
        ({"status": "READY_FOR_REVIEW"}, "REVIEW_READY", "/review"),
        ({"status": "SUBMISSION_UNCERTAIN"}, "SUBMISSION_UNCERTAIN", "/review"),
        ({"status": "SUBMITTED"}, "SUBMISSION_UNCERTAIN", "/review"),
        ({"status": "FAILED"}, "RUN_FAILED", "/review"),
    ],
)
def test_action_names_a_real_owned_subject(patch, kind, path):
    item = project_work_item(context(**patch))
    assert item.kind == kind
    assert item.application_id == "app-1"
    assert item.action_url == "/applications/app-1" + path
    assert item.required_actor == "CANDIDATE"
    assert item.status == "open"
    assert item.company == "Employer"


def test_duplicate_or_routine_events_cannot_change_identity():
    first = project_work_item(context(unanswered_fields=("notice",)))
    duplicate = project_work_item(context(unanswered_fields=("notice",)))
    assert first.id == duplicate.id
    assert project_work_item(context(unanswered_fields=())) is None
    assert project_work_item(context(unanswered_fields=("salary",))).id != first.id


async def test_invalid_cursor_fails_before_loading_candidate_work():
    from app.application.work.items import list_open_work
    from app.domain.common.errors import PermanentError
    from app.domain.common.pagination import Cursor
    from app.domain.common.text_norm import stable_hash

    class Repository:
        async def snapshot(self, candidate_id):
            raise AssertionError("invalid input must not scan owned work")

    cursor = Cursor(
        created_at=NOW.replace(tzinfo=None),
        entity_id=stable_hash("owned:open-work-v1")[:24] + "@identity",
    ).encode()
    with pytest.raises(PermanentError):
        await list_open_work(
            repository=Repository(), candidate_id="owned", cursor=cursor
        )
