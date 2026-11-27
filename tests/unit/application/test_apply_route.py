"""The apply-route read: provider, expected human step, handoff rule."""

from __future__ import annotations

import pytest

from app.application.capabilities.apply_route import apply_route

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("url", "provider"),
    [
        ("https://jobs.ashbyhq.com/hirehangar/abc", "ashby"),
        ("https://boards.greenhouse.io/x/jobs/1", "greenhouse"),
        ("https://jobs.lever.co/x/1", "lever"),
        ("https://apply.workable.com/gramian/j/3630C28B2A", "workable"),
        ("https://acme.wd5.myworkdayjobs.com/en/job", "workday"),
        ("https://example.test/careers", "unknown"),
        ("https://evilashbyhq.com/x", "unknown"),
    ],
)
def test_provider_by_host(url: str, provider: str) -> None:
    assert apply_route(url)["provider"] == provider


def test_never_solves_and_hands_off() -> None:
    route = apply_route("https://jobs.ashbyhq.com/hirehangar/abc")
    assert route["unattended_submit"] is False
    assert "reCAPTCHA" in route["expected_barrier"]
    assert any("Never solve" in step for step in route["human_handoff"])
