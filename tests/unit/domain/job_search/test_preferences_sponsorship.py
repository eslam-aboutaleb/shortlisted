"""The sponsorship policy on `SearchPreferences` (plan 29).

The policy is the one preference whose default decides whether the
feature exists at all: `IGNORE` is the behaviour a run had before the
option was written, so a saved configuration that never heard of it
must read back exactly as it was saved. The rest of the contract is the
one every other preference field holds — a member, a value or a name is
accepted, anything else is a named error, and the field round-trips
losslessly through both serializations next to the overfetch multiplier
plan 28 added.
"""

from __future__ import annotations

import json

import pytest

from app.domain.common.errors import PermanentError
from app.domain.job_search.preferences import (
    SearchLimits,
    SearchPreferences,
    SponsorshipPolicy,
)

pytestmark = pytest.mark.unit


class TestDefault:
    def test_the_default_preserves_the_behaviour_before_the_option(self) -> None:
        assert SponsorshipPolicy.IGNORE == "ignore"
        assert SearchPreferences().sponsorship_policy is SponsorshipPolicy.IGNORE
        assert (
            SearchPreferences.defaults().sponsorship_policy is SponsorshipPolicy.IGNORE
        )

    def test_the_vocabulary_is_closed(self) -> None:
        assert {policy.value for policy in SponsorshipPolicy} == {
            "ignore",
            "require",
            "prefer",
        }


class TestCoercion:
    @pytest.mark.parametrize("value", ["require", "REQUIRE", SponsorshipPolicy.REQUIRE])
    def test_a_member_a_value_and_a_name_all_resolve(self, value: object) -> None:
        prefs = SearchPreferences(sponsorship_policy=value)  # type: ignore[arg-type]
        assert prefs.sponsorship_policy is SponsorshipPolicy.REQUIRE

    @pytest.mark.parametrize("value", ["prefer", "PREFER", SponsorshipPolicy.PREFER])
    def test_prefer_resolves(self, value: object) -> None:
        prefs = SearchPreferences(sponsorship_policy=value)  # type: ignore[arg-type]
        assert prefs.sponsorship_policy is SponsorshipPolicy.PREFER

    def test_an_unknown_policy_is_a_named_error(self) -> None:
        with pytest.raises(PermanentError) as raised:
            SearchPreferences(sponsorship_policy="sometimes")  # type: ignore[arg-type]
        assert raised.value.details["field"] == "sponsorship policy"
        assert raised.value.details["allowed"] == ["ignore", "require", "prefer"]


class TestRoundTrip:
    def test_to_dict_carries_the_policy(self) -> None:
        prefs = SearchPreferences(sponsorship_policy=SponsorshipPolicy.REQUIRE)
        assert prefs.to_dict()["sponsorship_policy"] == "require"

    def test_a_default_configuration_serializes_ignore(self) -> None:
        assert SearchPreferences.defaults().to_dict()["sponsorship_policy"] == "ignore"

    @pytest.mark.parametrize("policy", list(SponsorshipPolicy))
    def test_the_dict_round_trip_is_lossless(self, policy: SponsorshipPolicy) -> None:
        prefs = SearchPreferences(sponsorship_policy=policy)
        assert SearchPreferences.from_dict(prefs.to_dict()) == prefs

    @pytest.mark.parametrize("policy", list(SponsorshipPolicy))
    def test_the_yaml_round_trip_is_lossless(self, policy: SponsorshipPolicy) -> None:
        prefs = SearchPreferences(sponsorship_policy=policy)
        assert SearchPreferences.from_yaml(prefs.to_yaml()) == prefs

    def test_the_policy_round_trips_alongside_the_overfetch_multiplier(self) -> None:
        # Both fields ride the same payload: one from plan 28, one from
        # plan 29, and neither may disturb the other.
        prefs = SearchPreferences(
            sponsorship_policy=SponsorshipPolicy.PREFER,
            limits=SearchLimits(discover=40, overfetch_factor=1.6),
        )
        restored = SearchPreferences.from_dict(json.loads(json.dumps(prefs.to_dict())))
        assert restored.sponsorship_policy is SponsorshipPolicy.PREFER
        assert restored.limits.overfetch_factor == 1.6

    def test_a_payload_written_before_the_option_reads_as_ignore(self) -> None:
        # An older build's saved preferences, or a newer build reading an
        # older payload: the option was not there, and the honest reading
        # is the default rather than a guess.
        prefs = SearchPreferences.from_dict({"included_roles": ("AI Engineer",)})
        assert prefs.sponsorship_policy is SponsorshipPolicy.IGNORE
        assert prefs.limits.overfetch_factor == 1.0

    def test_an_unknown_key_is_still_ignored(self) -> None:
        prefs = SearchPreferences.from_dict(
            {"sponsorship_policy": "require", "nonsense": 1}
        )
        assert prefs.sponsorship_policy is SponsorshipPolicy.REQUIRE
