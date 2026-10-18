"""Explicit policy collaborator for tests using fake application/browser data."""

from app.application.application.submit import SubmissionRequest


async def allow_fixture_submission(request: SubmissionRequest) -> None:
    del request
