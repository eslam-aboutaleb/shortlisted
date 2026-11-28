"""A visible CAPTCHA after the click stops the run with structured details."""

from __future__ import annotations

import pytest

from app.application.application.submit import CaptchaChallengeShownError, _await_confirmed
from app.infrastructure.ats.base import BaseATSAdapter, visible_captcha_challenge


class _Page:
    def __init__(self, evaluated: object) -> None:
        self._evaluated = evaluated

    async def evaluate(self, _script: str) -> object:
        if isinstance(self._evaluated, Exception):
            raise self._evaluated
        return self._evaluated


class _Adapter:
    def __init__(self, challenge: str | None) -> None:
        self._challenge = challenge

    async def detect_submission(self, _page: object) -> bool:
        return False

    async def captcha_challenge(self, _page: object) -> str | None:
        return self._challenge


async def test_a_visible_challenge_raises_instead_of_waiting_out_the_confirmation() -> None:
    with pytest.raises(CaptchaChallengeShownError) as shown:
        await _await_confirmed(_Adapter("recaptcha"), object())
    assert shown.value.kind == "recaptcha"


@pytest.mark.parametrize("value", ["recaptcha", "hcaptcha"])
async def test_the_page_probe_names_the_vendor(value: str) -> None:
    assert await visible_captcha_challenge(_Page(value)) == value


@pytest.mark.parametrize("value", [None, "other", RuntimeError("closed")])
async def test_no_visible_challenge_is_none(value: object) -> None:
    assert await visible_captcha_challenge(_Page(value)) is None


async def test_the_adapter_exposes_the_probe() -> None:
    assert await BaseATSAdapter().captcha_challenge(_Page("hcaptcha")) == "hcaptcha"
