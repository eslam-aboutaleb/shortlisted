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


# ---------------------------------------------------------------------------
# The allow-list names kinds, and a kind covers every board of it
# ---------------------------------------------------------------------------

#: Board tokens a deployment might list. A Greenhouse board token is a
#: public board identifier rather than a credential.
BOARDS = ("acme", "beta", "gamma-labs")


def test_a_kind_allow_list_entry_admits_every_board_of_it() -> None:
    """One `greenhouse` entry covers a deployment's whole board list.

    A registration is `(kind, board)` and the gate answers about
    the kind, so several boards register through one allow-list
    entry. Were the board itself matched, an operator who listed
    five boards would register none of them and be told nothing.
    """
    policy = CompliancePolicy(ComplianceSettings(allowed_sources=("greenhouse",)))

    for board in BOARDS:
        policy.require_registrable("greenhouse", identity=board)
        assert policy.can_register("greenhouse")
        record = policy.compliance_for("greenhouse", identity=board)
        assert record.allowed is True
        assert record.name == "greenhouse"
        assert record.identity == board


def test_a_kind_nobody_listed_is_refused_for_every_board() -> None:
    """Default-deny is per kind, so no board of an unlisted kind gets in."""
    policy = CompliancePolicy(ComplianceSettings(allowed_sources=("greenhouse",)))

    for board in BOARDS:
        assert not policy.can_register("adzuna")
        assert not policy.compliance_for("adzuna", identity=board).allowed
        with pytest.raises(BlockedError) as excinfo:
            policy.require_registrable("adzuna", identity=board)
        assert excinfo.value.rule == "source_allow_list"
        # The refusal names the kind that is missing and the board that
        # asked, so an operator learns which of their boards was refused.
        assert excinfo.value.details["source"] == "adzuna"
        assert excinfo.value.details["identity"] == board


def test_a_refusal_with_no_board_states_no_identity() -> None:
    """A source with no board of its own leaves no identity in the audit."""
    policy = CompliancePolicy(ComplianceSettings(allowed_sources=("greenhouse",)))

    with pytest.raises(BlockedError) as excinfo:
        policy.require_registrable("adzuna")

    assert "identity" not in excinfo.value.details


def test_a_board_never_loosens_linkedins_restrictions() -> None:
    """Per-board registration changes the keying, not LinkedIn's policy.

    LinkedIn may never be searched, whichever board asked: the
    restriction set is the kind's and a board inherits all of it.
    """
    policy = CompliancePolicy(ComplianceSettings())

    for board in BOARDS:
        record = policy.compliance_for("linkedin", identity=board)
        assert record.allowed
        assert SourceMode.SEARCH not in record.modes
        assert SourceMode.PASTED_URL in record.modes
        assert "browser_automation" in LinkedInPolicy.FORBIDDEN
        with pytest.raises(BlockedError):
            policy.require_registrable(
                "linkedin", mode=SourceMode.SEARCH, identity=board
            )
        policy.require_registrable(
            "linkedin", mode=SourceMode.PASTED_URL, identity=board
        )


def test_the_allow_list_is_configurable() -> None:
    policy = CompliancePolicy(ComplianceSettings(allowed_sources=("only-this",)))
    assert policy.can_register("only-this")
    assert not policy.can_register("greenhouse")


# ---------------------------------------------------------------------------
# The credentials-driven automation opt-in (spec §11)
# ---------------------------------------------------------------------------


def test_the_opt_in_opens_search_for_linkedin_alone() -> None:
    policy = CompliancePolicy(ComplianceSettings(), linkedin_search=True)
    policy.require_registrable("linkedin", mode=SourceMode.SEARCH)
    record = policy.compliance_for("linkedin")
    assert SourceMode.SEARCH in record.modes
    assert SourceMode.PASTED_URL in record.modes
    # Applying through LinkedIn is not a source mode at all, so the opt-in
    # cannot widen into it: the modes are search plus the three manual ones.
    assert set(record.modes) == {
        SourceMode.SEARCH,
        SourceMode.PASTED_URL,
        SourceMode.JOB_ALERT,
        SourceMode.MANUAL,
    }


def test_the_opt_in_changes_nothing_for_other_sources_or_other_modes() -> None:
    policy = CompliancePolicy(ComplianceSettings(), linkedin_search=True)
    # The allow-list still governs everything else.
    with pytest.raises(BlockedError):
        policy.require_registrable("evil-scraper")
    # And the default remains refusal: the flag defaults to off.
    default = CompliancePolicy(ComplianceSettings())
    with pytest.raises(BlockedError):
        default.require_registrable("linkedin", mode=SourceMode.SEARCH)
    assert not LinkedInPolicy.allows(SourceMode.SEARCH)
    assert LinkedInPolicy.allows(SourceMode.SEARCH, automation_opt_in=True)
