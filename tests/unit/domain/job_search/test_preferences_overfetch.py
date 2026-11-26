"""The discovery overfetch multiplier on `SearchLimits` (plan 28).

The multiplier is the one limit field that is not a budget: it says how
many times the discover cap a cost-free job board may be asked for. So
its contract is bounding and rounding, not arithmetic:

* it defaults to 1.0, which is the behaviour a run had before the
  option existed, so a configuration that never heard of it is safe;
* it is bounded on both sides — below 1.0 it would ask for fewer
  postings than the candidate's own cap, above 2.0 it would fan out
  further than the extra fetch can pay for;
* `NaN` is refused rather than compared, because it compares false
  against every bound and would poison the arithmetic downstream;
* it round-trips losslessly through both `to_dict` and YAML.
"""

from __future__ import annotations

import json

import pytest

from app.domain.common.errors import PermanentError
from app.domain.job_search.preferences import (
    DEFAULT_OVERFETCH_FACTOR,
    MAX_DISCOVER,
    MAX_OVERFETCH_FACTOR,
    MIN_OVERFETCH_FACTOR,
    SearchLimits,
    SearchPreferences,
)

pytestmark = pytest.mark.unit


class TestBounds:
    def test_the_default_widens_nothing(self) -> None:
        assert DEFAULT_OVERFETCH_FACTOR == 1.0
        assert SearchLimits().overfetch_factor == 1.0

    def test_a_factor_below_one_is_refused(self) -> None:
        # Asking for fewer postings than the candidate's own cap is not
        # a smaller budget; it is a different request than the one the
        # preferences describe.
        with pytest.raises(PermanentError):
            SearchLimits(overfetch_factor=0.5)

    def test_a_factor_above_the_ceiling_is_refused(self) -> None:
        with pytest.raises(PermanentError):
            SearchLimits(overfetch_factor=MAX_OVERFETCH_FACTOR + 0.1)

    def test_both_bounds_are_accepted(self) -> None:
        assert (
            SearchLimits(overfetch_factor=MIN_OVERFETCH_FACTOR).overfetch_factor == 1.0
        )
        assert (
            SearchLimits(overfetch_factor=MAX_OVERFETCH_FACTOR).overfetch_factor == 2.0
        )

    def test_a_mid_range_factor_is_kept(self) -> None:
        assert SearchLimits(overfetch_factor=1.4).overfetch_factor == 1.4

    def test_a_whole_number_factor_is_coerced(self) -> None:
        # A JSON round-trip stores 1.0 as 1; that is the same
        # configuration, not a different one.
        assert SearchLimits(overfetch_factor=2).overfetch_factor == 2.0

    @pytest.mark.parametrize("value", ["1.5", None, True, [1.5], {"factor": 1.5}])
    def test_a_non_number_is_refused(self, value: object) -> None:
        with pytest.raises(PermanentError):
            SearchLimits(overfetch_factor=value)  # type: ignore[arg-type]

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_a_non_finite_factor_is_refused(self, value: float) -> None:
        # NaN compares false against every bound, so it would sail
        # through a plain range check and reach the multiply.
        with pytest.raises(PermanentError):
            SearchLimits(overfetch_factor=value)

    def test_the_error_names_the_field(self) -> None:
        with pytest.raises(PermanentError) as raised:
            SearchLimits(overfetch_factor=3.0)
        assert raised.value.details["field"] == "limits.overfetch_factor"


class TestRoundTrip:
    def test_to_dict_carries_the_factor(self) -> None:
        limits = SearchLimits(discover=MAX_DISCOVER, overfetch_factor=1.4)
        assert limits.to_dict()["overfetch_factor"] == 1.4

    def test_a_default_configuration_serializes_the_factor(self) -> None:
        assert (
            SearchPreferences.defaults().to_dict()["limits"]["overfetch_factor"] == 1.0
        )

    def test_dict_round_trip_is_lossless(self) -> None:
        limits = SearchLimits(discover=40, shortlist=20, overfetch_factor=1.6)
        assert SearchLimits.from_dict(limits.to_dict()) == limits

    def test_yaml_round_trip_is_lossless(self) -> None:
        prefs = SearchPreferences(
            limits=SearchLimits(discover=40, overfetch_factor=1.6)
        )
        assert SearchPreferences.from_yaml(prefs.to_yaml()) == prefs

    def test_a_factor_written_as_an_integer_round_trips(self) -> None:
        # What a JSON round-trip actually produces.
        data = json.loads(json.dumps(SearchLimits(overfetch_factor=2).to_dict()))
        assert SearchLimits.from_dict(data).overfetch_factor == 2.0

    def test_a_missing_factor_reads_as_no_widening(self) -> None:
        # An older payload, or an older build reading a newer one: the
        # option was not there, and the honest reading is "no widening"
        # rather than a guess.
        assert SearchLimits.from_dict({"discover": 50}).overfetch_factor == 1.0

    def test_preferences_from_dict_reads_the_factor(self) -> None:
        prefs = SearchPreferences.from_dict(
            {"limits": {"discover": 50, "overfetch_factor": 1.7}}
        )
        assert prefs.limits.discover == 50
        assert prefs.limits.overfetch_factor == 1.7
