"""The egress guard's LinkedIn deny, and the one flag that lifts it.

The guard exists so no application run can ever drift into LinkedIn
automation: redirects, frames and subresources are refused at the
network boundary. The opt-in LinkedIn source's own runs carry
`allow_linkedin`, and nothing else does.
"""

from __future__ import annotations

import pytest

from app.infrastructure.browser.routes import EgressPolicy

pytestmark = pytest.mark.unit


def test_linkedin_hosts_are_denied_by_default() -> None:
    policy = EgressPolicy.for_run(target_host="boards.greenhouse.io")
    for url in (
        "https://www.linkedin.com/feed/",
        "https://www.linkedin.com/voyager/api/jobs/jobPostings/123",
        "https://static.licdn.com/aero-v1/sc/h/abc",
    ):
        decision = policy.check(url)
        assert not decision.allowed, url


def test_the_source_flag_lifts_only_the_linkedin_rule() -> None:
    policy = EgressPolicy.for_run(
        target_host="www.linkedin.com",
        extra_hosts={"static.licdn.com"},
        allow_linkedin=True,
    )
    assert policy.check("https://www.linkedin.com/feed/").allowed
    assert policy.check(
        "https://www.linkedin.com/voyager/api/jobs/jobPostings/1"
    ).allowed
    # Every other rule still applies: an unknown host is still refused.
    assert not policy.check("https://evil.example.com/").allowed


def test_with_hosts_preserves_the_flag() -> None:
    policy = EgressPolicy.for_run(
        target_host="www.linkedin.com", allow_linkedin=True
    ).with_hosts("media.licdn.com")
    assert policy.allow_linkedin
    assert policy.check("https://media.licdn.com/dms/image/x").allowed

    denied = EgressPolicy.for_run(target_host="boards.greenhouse.io").with_hosts(
        "www.linkedin.com"
    )
    # Allowing the host is not allowing the site: the LinkedIn rule is
    # separate and still refuses without the flag.
    assert not denied.check("https://www.linkedin.com/feed/").allowed
