"""Revocation is checked again before a pending browser mutation."""

from dataclasses import replace

import pytest
from tests.unit.application.application.test_unmatched_questions import (
    _answered_plan,
    _engine,
)

from app.application.application.planner import FieldOrigin, PlannedField
from app.domain.application_answer.classification import QuestionCategory
from app.domain.common.errors import BlockedError
from app.domain.common.ids import ApplicationId
from app.domain.ports import FieldKind

pytestmark = pytest.mark.unit


async def test_disabled_browser_blocks_launch_before_navigation():
    async def deny():
        raise BlockedError("Browser is disabled", rule="USER_DISABLED")

    identity = ApplicationId("disabled-browser")
    harness = _engine(plans=(_answered_plan(identity),), authorize_browser=deny)
    with pytest.raises(BlockedError, match="disabled"):
        await harness.start(await harness.request(identity))
    assert harness.factory.opened == 0
    assert harness.browser.navigated == []
    assert harness.adapter.filled == []


async def test_revocation_between_fields_blocks_the_next_mutation():
    enabled = True

    async def authorize():
        if not enabled:
            raise BlockedError("Browser is disabled", rule="USER_DISABLED")

    identity = ApplicationId("revoked-browser")
    plan = _answered_plan(identity)
    plan = replace(
        plan,
        fields=(
            *plan.fields,
            PlannedField(
                field_id="full_name",
                label="Full name",
                kind=FieldKind.TEXT,
                required=True,
                category=QuestionCategory.OPEN_ENDED,
                answer="Fixture Candidate",
                origin=FieldOrigin.USER_PROVIDED,
                confidence=1.0,
            ),
        ),
    )
    harness = _engine(plans=(plan,), authorize_browser=authorize)
    original = harness.adapter.fill_unresolved

    async def fill_then_revoke(page, field, answer):
        nonlocal enabled
        await original(page, field, answer)
        enabled = False

    harness.adapter.fill_unresolved = fill_then_revoke
    with pytest.raises(BlockedError, match="disabled"):
        await harness.execute(await harness.request(identity))
    assert harness.adapter.unresolved == [("employment_type", "Full-time")]
    assert harness.adapter.filled == []


async def test_revocation_after_launch_closes_unregistered_session():
    enabled = True

    async def authorize():
        if not enabled:
            raise BlockedError("Browser is disabled", rule="USER_DISABLED")

    identity = ApplicationId("revoked-after-launch")
    harness = _engine(plans=(_answered_plan(identity),), authorize_browser=authorize)
    original = harness.factory.open

    async def open_then_revoke():
        nonlocal enabled
        session = await original()
        enabled = False
        return session

    harness.factory.open = open_then_revoke
    with pytest.raises(BlockedError):
        await harness.start(await harness.request(identity))
    assert harness.factory.opened == 1
    assert harness.browser.navigated == []
    assert harness.browser.closed is True
