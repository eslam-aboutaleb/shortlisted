from datetime import UTC, datetime, timedelta

import pytest

from app.domain.application.authorization import SubmissionAuthorization, snapshot_hash
from app.domain.common.errors import NeedsUserActionError


def test_authorization_binds_every_value_and_expires():
    now = datetime(2026, 10, 26, tzinfo=UTC)
    values = {
        "candidate_id": "a",
        "job_id": "j",
        "application_id": "app",
        "recipient": "https://employer.test/apply",
        "resume_id": "cv",
        "resume_hash": "sha",
        "fields": [{"id": "name", "value": "Alice"}],
    }
    grant = SubmissionAuthorization(
        "grant", "a", "app", snapshot_hash(values), now, now + timedelta(minutes=10)
    )
    grant.validate("a", "app", snapshot_hash(values), now)
    for changed in [
        dict(values, resume_hash="changed"),
        dict(values, recipient="https://other.test"),
        dict(values, fields=[]),
    ]:
        with pytest.raises(NeedsUserActionError):
            grant.validate("a", "app", snapshot_hash(changed), now)
    with pytest.raises(NeedsUserActionError):
        grant.validate("b", "app", snapshot_hash(values), now)
    with pytest.raises(NeedsUserActionError):
        grant.validate("a", "app", snapshot_hash(values), now + timedelta(minutes=11))
