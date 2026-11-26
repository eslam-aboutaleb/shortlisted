"""Functional browser diagnostics exercise the real manager and ATS adapter."""

from unittest.mock import AsyncMock

import pytest

from app.domain.common.errors import BlockedError
from app.infrastructure.browser.functional_probe import NativeBrowserFunctionalProbe

pytestmark = pytest.mark.browser


async def test_functional_browser_inspects_and_fills_fixture_without_submit_or_egress(
    settings,
):
    authorize = AsyncMock()
    result = await NativeBrowserFunctionalProbe(settings.browser).run(
        authorize=authorize
    )
    assert result.success is True
    assert result.inspected_fields == result.filled_fields == 2
    assert result.submission_attempts == result.external_requests == 0
    assert authorize.await_count >= 4


async def test_functional_browser_does_not_certify_a_broken_fixture(settings):
    result = await NativeBrowserFunctionalProbe(
        settings.browser, fixture_html="<h1>No form controls</h1>"
    ).run(authorize=AsyncMock())
    assert result.success is False
    assert (
        result.filled_fields
        == result.submission_attempts
        == result.external_requests
        == 0
    )


async def test_functional_browser_rechecks_revocation_before_filling(settings):
    authorize = AsyncMock(
        side_effect=[None, BlockedError("Disabled", rule="USER_DISABLED")]
    )
    with pytest.raises(BlockedError, match="Disabled"):
        await NativeBrowserFunctionalProbe(settings.browser).run(authorize=authorize)
    assert authorize.await_count == 2
