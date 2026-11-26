"""The sponsorship filter in the hard-filter chain (plan 29).

The policy matrix is the point of the feature: `ignore` keeps everything
a run would have kept before the filter existed, `prefer` filters nothing
and only lets the signal speak, and `require` filters out both the
refusals and the postings that say nothing. The matrix below walks all
nine combinations, so a policy that quietly starts filtering — or stops
filtering a refusal — fails here rather than in a candidate's cycle.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.application.job.filters import (
    FilterReason,
    HardFilterChain,
    SponsorshipFilter,
)
from app.domain.common.clock import FrozenClock
from app.domain.common.ids import JobId
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences, SponsorshipPolicy
from app.domain.job_search.sponsorship import SponsorshipTier, analyze_sponsorship

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

DESCRIPTION = "Build the AI platform."
OFFER = "Visa sponsorship is available for this role."
REFUSAL = "We will not sponsor a work visa."
SILENT = "Build the AI platform and ship it."


def _job(description: str = DESCRIPTION) -> Job:
    return Job(
        id=JobId("job-1"),
        source="greenhouse",
        source_job_id="ext-1",
        title="Senior AI Engineer",
        company="Acme",
        company_normalized="acme",
        description=description,
        posted_at=NOW - timedelta(days=1),
        fingerprint="fp-1",
    )


def _prefs(policy: SponsorshipPolicy) -> SearchPreferences:
    return SearchPreferences(sponsorship_policy=policy)


def _apply(
    policy: SponsorshipPolicy,
    description: str,
    chain: HardFilterChain | None = None,
) -> tuple[tuple[Job, ...], tuple[tuple[str, ...], ...]]:
    kept, rejected = (chain or HardFilterChain(clock=FrozenClock(start=NOW))).apply(
        [_job(description)], _prefs(policy)
    )
    return kept, tuple(rejection.reasons for rejection in rejected)


def _tier(description: str) -> SponsorshipTier:
    return analyze_sponsorship(_job(description)).tier


class TestPolicyMatrix:
    @pytest.mark.parametrize("policy", list(SponsorshipPolicy))
    @pytest.mark.parametrize(
        ("description", "tier"),
        [
            (OFFER, SponsorshipTier.OFFER),
            (REFUSAL, SponsorshipTier.REFUSAL),
            (SILENT, SponsorshipTier.SILENCE),
        ],
    )
    def test_the_matrix(
        self,
        policy: SponsorshipPolicy,
        description: str,
        tier: SponsorshipTier,
    ) -> None:
        # The matrix is what the plan specifies: only `require` filters,
        # and under `require` only an offer survives.
        assert _tier(description) is tier
        kept, rejected = _apply(policy, description)
        if policy is SponsorshipPolicy.REQUIRE and tier is not SponsorshipTier.OFFER:
            assert kept == ()
            assert rejected == ((FilterReason.SPONSORSHIP_REFUSED,),)
        else:
            assert len(kept) == 1
            assert rejected == ()


class TestIgnore:
    def test_the_default_policy_keeps_every_tier(self) -> None:
        for description in (OFFER, REFUSAL, SILENT):
            kept, rejected = _apply(SponsorshipPolicy.IGNORE, description)
            assert len(kept) == 1
            assert rejected == ()

    def test_default_preferences_keep_an_explicit_refusal(self) -> None:
        # The behaviour a run had today: no sponsorship filter existed, and
        # a saved configuration that never set the policy is unchanged.
        kept, rejected = HardFilterChain(clock=FrozenClock(start=NOW)).apply(
            [_job(REFUSAL)], SearchPreferences()
        )
        assert len(kept) == 1
        assert rejected == ()


class TestRequire:
    def test_a_refusal_is_rejected(self) -> None:
        assert _apply(SponsorshipPolicy.REQUIRE, REFUSAL)[1] == (
            (FilterReason.SPONSORSHIP_REFUSED,),
        )

    def test_silence_is_rejected_too(self) -> None:
        # A candidate who needs sponsorship is not served by a posting that
        # might not offer it, so an unchecked floor does not silently pass.
        kept, rejected = _apply(SponsorshipPolicy.REQUIRE, SILENT)
        assert kept == ()
        assert rejected == ((FilterReason.SPONSORSHIP_REFUSED,),)

    def test_an_offer_survives(self) -> None:
        kept, rejected = _apply(SponsorshipPolicy.REQUIRE, OFFER)
        assert len(kept) == 1
        assert rejected == ()

    def test_the_boundary_phrase_is_rejected_end_to_end(self) -> None:
        # "will not sponsor" reaches the chain as a refusal, not an offer.
        kept, rejected = _apply(
            SponsorshipPolicy.REQUIRE, "We will not sponsor a visa."
        )
        assert kept == ()
        assert rejected == ((FilterReason.SPONSORSHIP_REFUSED,),)


class TestPrefer:
    @pytest.mark.parametrize("description", [OFFER, REFUSAL, SILENT])
    def test_prefer_never_filters(self, description: str) -> None:
        # The signal is wanted, the veto is not: the posting survives and
        # the tier still reaches the red_flags dimension.
        kept, rejected = _apply(SponsorshipPolicy.PREFER, description)
        assert len(kept) == 1
        assert rejected == ()


class TestReasonCode:
    def test_the_code_is_a_stable_lowercase_string(self) -> None:
        assert FilterReason.SPONSORSHIP_REFUSED == "sponsorship_refused"
        assert str(FilterReason.SPONSORSHIP_REFUSED) == "sponsorship_refused"

    def test_the_code_is_part_of_the_closed_reason_vocabulary(self) -> None:
        assert FilterReason.SPONSORSHIP_REFUSED in set(FilterReason)


class TestComposition:
    def test_the_filter_is_appended_last_with_the_candidates_policy(self) -> None:
        chain = HardFilterChain(clock=FrozenClock(start=NOW))
        specifications = chain.specifications(_prefs(SponsorshipPolicy.REQUIRE))
        assert len(specifications) == 11
        last = specifications[-1]
        assert isinstance(last, SponsorshipFilter)
        assert last.policy is SponsorshipPolicy.REQUIRE
        assert last.reason == FilterReason.SPONSORSHIP_REFUSED

    def test_the_reason_is_reported_after_the_spec_order_reasons(self) -> None:
        prefs = SearchPreferences(
            max_age_days=1,
            seniority_levels=(),
            sponsorship_policy=SponsorshipPolicy.REQUIRE,
        )
        chain = HardFilterChain(clock=FrozenClock(start=NOW))
        job = Job(
            id=JobId("job-1"),
            source="greenhouse",
            source_job_id="ext-1",
            title="Senior AI Engineer",
            company="Acme",
            company_normalized="acme",
            description=REFUSAL,
            posted_at=NOW - timedelta(days=5),
        )
        _kept, rejected = chain.apply([job], prefs)
        assert rejected[0].reasons == (
            FilterReason.STALE_POSTING,
            FilterReason.SPONSORSHIP_REFUSED,
        )

    def test_the_filter_is_usable_standalone(self) -> None:
        specification = SponsorshipFilter(SponsorshipPolicy.REQUIRE)
        assert specification.is_satisfied_by(_job(OFFER))
        assert not specification.is_satisfied_by(_job(REFUSAL))
        assert not specification.is_satisfied_by(_job(SILENT))

    def test_the_filter_defaults_to_filtering_nothing(self) -> None:
        specification = SponsorshipFilter()
        assert specification.policy is SponsorshipPolicy.IGNORE
        assert specification.is_satisfied_by(_job(REFUSAL))


class TestDeploymentSwitch:
    def test_a_disabled_stage_filters_nothing(self) -> None:
        chain = HardFilterChain(
            clock=FrozenClock(start=NOW), sponsorship_signals_enabled=False
        )
        kept, rejected = chain.apply([_job(REFUSAL)], _prefs(SponsorshipPolicy.REQUIRE))
        assert len(kept) == 1
        assert rejected == ()

    def test_the_stage_is_on_by_default(self) -> None:
        chain = HardFilterChain(clock=FrozenClock(start=NOW))
        assert chain.sponsorship_signals_enabled is True
