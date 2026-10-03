"""Source compliance: the registration allow-list (spec §11).

A source that is not in the allow-list cannot be registered
at all. LinkedIn is allowed only in user-pasted-URL, job-alert
and manual modes: no search, no scraping, no browser automation.
"""

from __future__ import annotations

import pytest

from app.config.settings import ComplianceSettings
from app.domain.common.errors import BlockedError
from app.infrastructure.sources.compliance import (
    CompliancePolicy,
    LinkedInPolicy,
    SourceMode,
)


class _FakeSource:
    """A source stand-in; only its name matters to the policy."""

    def __init__(self, name: str) -> None:
        self.name = name


def test_a_source_not_in_the_allow_list_cannot_be_registered() -> None:
    policy = CompliancePolicy(ComplianceSettings(allowed_sources=("greenhouse",)))
    with pytest.raises(BlockedError) as excinfo:
        policy.require_registrable("evil-scraper")
    assert excinfo.value.rule == "source_allow_list"


def test_an_allowed_source_passes_the_gate() -> None:
    policy = CompliancePolicy(ComplianceSettings())
    policy.require_registrable("greenhouse")
    policy.require_registrable("generic")


def test_linkedin_is_registered_only_in_pasted_url_mode() -> None:
    policy = CompliancePolicy(ComplianceSettings())
    with pytest.raises(BlockedError):
        policy.require_registrable("linkedin", mode=SourceMode.SEARCH)
    policy.require_registrable("linkedin", mode=SourceMode.PASTED_URL)
    policy.require_registrable("linkedin", mode=SourceMode.JOB_ALERT)
    policy.require_registrable("linkedin", mode=SourceMode.MANUAL)


def test_linkedin_policy_documents_the_forbidden_practices() -> None:
    assert SourceMode.SEARCH not in LinkedInPolicy.MODES
    assert "scraping" in LinkedInPolicy.FORBIDDEN
    assert "browser_automation" in LinkedInPolicy.FORBIDDEN
    assert not LinkedInPolicy.allows(SourceMode.SEARCH)
    assert LinkedInPolicy.allows(SourceMode.PASTED_URL)


def test_compliance_for_reports_the_source_modes() -> None:
    policy = CompliancePolicy(ComplianceSettings())
    linkedin = policy.compliance_for("linkedin")
    assert linkedin.allowed
    assert SourceMode.SEARCH not in linkedin.modes
    assert SourceMode.PASTED_URL in linkedin.modes
    greenhouse = policy.compliance_for("greenhouse")
    assert greenhouse.allowed
    assert SourceMode.SEARCH in greenhouse.modes
    unknown = policy.compliance_for("not-a-source")
    assert not unknown.allowed


def test_the_allow_list_is_configurable() -> None:
    policy = CompliancePolicy(
        ComplianceSettings(allowed_sources=("only-this",))
    )
    assert policy.can_register("only-this")
    assert not policy.can_register("greenhouse")
