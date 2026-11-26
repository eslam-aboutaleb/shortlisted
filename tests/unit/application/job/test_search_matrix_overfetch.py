"""The per-source fetch limit (plan 28).

`fetch_limit` is the one place a discover cap becomes the number a
source is actually asked for. It is deliberately arithmetic and
nothing else: it never decides whom to ask for more, it never touches
a filter, and it always leaves a ceiling in place.

The four properties worth pinning:

* a cost-free source gets `factor` times the cap, rounded **up** —
  rounding down would hand back part of the widening;
* a metered source gets the plain cap whatever the factor is, because
  every page of its answer is billed;
* a factor of 1.0 returns the cap untouched, so a default
  configuration behaves exactly as it did before the option existed;
* the widened figure never exceeds `MAX_DISCOVER`, so even the loosest
  saved configuration has a hard ceiling on one query's fan-out.

The float case is not paranoia: `50 * 1.4` is `70.00000000000001` in
binary floating point, and rounding that up unchanged would ask for 71
every time the true answer is 70.
"""

from __future__ import annotations

import pytest

from app.application.job.search_matrix import expand, fetch_limit
from app.domain.job_search.preferences import (
    DEFAULT_OVERFETCH_FACTOR,
    MAX_DISCOVER,
    MAX_OVERFETCH_FACTOR,
    SearchLimits,
    SearchPreferences,
)

pytestmark = pytest.mark.unit


class TestFactorMath:
    @pytest.mark.parametrize(
        ("discover", "factor", "expected"),
        [
            (50, 1.4, 70),
            (50, 2.0, 100),
            (50, 1.0, 50),
            (33, 1.4, 47),
            (10, 1.25, 13),
            (1, 1.1, 2),
            (0, 2.0, 0),
        ],
    )
    def test_a_cost_free_source_gets_the_multiplied_cap(
        self, discover: int, factor: float, expected: int
    ) -> None:
        assert fetch_limit(discover, factor, overfetch=True) == expected

    def test_the_widening_rounds_up_never_down(self) -> None:
        # 33 * 1.4 = 46.2: the candidate asked for 1.4x, so they get 47
        # postings asked for and not 46.
        assert fetch_limit(33, 1.4, overfetch=True) == 47
        assert fetch_limit(33, 1.4, overfetch=True) > 33

    def test_binary_float_noise_does_not_add_a_posting(self) -> None:
        # 1.1 is not representable in binary, and 50 * 1.1 lands just
        # above the true 55. Rounding up that raw product would ask for
        # 56 postings when the candidate's factor says 55.
        assert 50 * 1.1 > 55.0
        assert fetch_limit(50, 1.1, overfetch=True) == 55

    def test_a_tenths_factor_stays_within_one_of_its_product(self) -> None:
        for discover in (5, 10, 15, 20, 25, 50, 100, 250):
            widened = fetch_limit(discover, 1.1, overfetch=True)
            assert widened in (round(discover * 1.1), round(discover * 1.1) + 1)

    def test_the_product_is_accounted_for_exactly(self) -> None:
        assert fetch_limit(50, 1.5, overfetch=True) == 75
        assert fetch_limit(25, 1.5, overfetch=True) == 38


class TestMeteredSources:
    def test_a_metered_source_keeps_the_plain_cap(self) -> None:
        assert fetch_limit(50, MAX_OVERFETCH_FACTOR, overfetch=False) == 50

    def test_a_metered_source_ignores_a_fractional_factor_too(self) -> None:
        assert fetch_limit(50, 1.4, overfetch=False) == 50

    def test_a_factor_of_one_widens_nothing(self) -> None:
        assert fetch_limit(50, DEFAULT_OVERFETCH_FACTOR, overfetch=True) == 50


class TestCeiling:
    def test_the_widened_limit_never_exceeds_max_discover(self) -> None:
        assert (
            fetch_limit(MAX_DISCOVER, MAX_OVERFETCH_FACTOR, overfetch=True)
            == MAX_DISCOVER
        )

    def test_the_ceiling_holds_for_any_saved_factor(self) -> None:
        for discover in (1, 10, 250, 499, 500):
            assert (
                fetch_limit(discover, MAX_OVERFETCH_FACTOR, overfetch=True)
                <= MAX_DISCOVER
            )

    def test_the_plain_cap_is_returned_untouched_below_the_ceiling(self) -> None:
        assert fetch_limit(MAX_DISCOVER, 1.0, overfetch=True) == MAX_DISCOVER


class TestMatrixUnchanged:
    """The matrix is source-agnostic, so it never widens its own queries."""

    def test_every_query_carries_the_plain_cap(self) -> None:
        prefs = SearchPreferences(
            included_roles=("AI Engineer", "Backend Engineer"),
            limits=SearchLimits(discover=50, overfetch_factor=2.0),
        )
        matrix = expand(prefs)
        assert len(matrix.queries) == 3
        for query in matrix.queries:
            assert query.limit == 50

    def test_a_default_configuration_is_unaffected(self) -> None:
        matrix = expand(SearchPreferences(included_roles=("AI Engineer",)))
        for query in matrix.queries:
            assert query.limit == SearchLimits().discover
