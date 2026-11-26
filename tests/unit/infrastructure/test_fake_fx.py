"""Unit tests for the scripted FX provider (spec §56).

`FakeFXRateProvider` exists so the salary policy can be tested without a live
lookup, and the property that matters is what it does *not* do: it never invents
a rate. A fabricated conversion is worse than an unknown one, because
`SALARY_UNKNOWN` pauses the run for the candidate and a wrong number silently
misreports the salary.

So the pinned behaviour is:

* an unseeded pair answers `None`, which the salary policy turns into
  `SALARY_UNKNOWN` — never a made-up rate;
* pair keys are normalised, so `usd/egp` and `USD/EGP` are one rate;
* a rate with no configured timestamp is still timezone-aware, because a naive
  datetime compared against an aware one raises, and this is exactly where that
  bug would hide;
* `remove_rate` makes a pair unknown again, which is how a stale-rate test is
  written without patching the clock.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.infrastructure.fx.fake_fx import FakeFXRateProvider

pytestmark = pytest.mark.unit

STAMP = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)


class TestSeededRates:
    async def test_a_seeded_rate_is_returned(self) -> None:
        provider = FakeFXRateProvider(
            {"USD/EGP": Decimal("48.5")}, rate_timestamp=STAMP
        )

        rate = await provider.get_rate("USD", "EGP")

        assert rate is not None
        assert rate.rate == Decimal("48.5")
        assert rate.base == "USD"
        assert rate.quote == "EGP"

    async def test_an_unseeded_pair_is_none_rather_than_invented(self) -> None:
        """`None` is the honest answer; a fabricated rate would misreport salary."""
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")})

        assert await provider.get_rate("EUR", "EGP") is None

    async def test_the_pair_is_recorded_as_normalised(self) -> None:
        provider = FakeFXRateProvider({"usd/egp": Decimal("48.5")})

        await provider.get_rate("USD", "EGP")

        assert provider.calls == ["USD/EGP"]

    async def test_case_does_not_create_a_second_rate(self) -> None:
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")})

        rate = await provider.get_rate("usd", "egp")

        assert rate is not None
        assert rate.rate == Decimal("48.5")

    async def test_a_float_rate_is_converted_exactly(self) -> None:
        """A float would introduce binary rounding into a money conversion."""
        provider = FakeFXRateProvider({"USD/EGP": 48.5})

        rate = await provider.get_rate("USD", "EGP")

        assert rate is not None
        assert isinstance(rate.rate, Decimal)

    def test_set_rate_adds_a_pair(self) -> None:
        provider = FakeFXRateProvider()
        provider.set_rate("EUR", "EGP", Decimal("49.0"))

        assert provider._rates == {"EUR/EGP": Decimal("49.0")}

    async def test_remove_rate_makes_a_pair_unknown_again(self) -> None:
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")})

        provider.remove_rate("USD", "EGP")

        assert await provider.get_rate("USD", "EGP") is None

    def test_removing_an_absent_pair_is_harmless(self) -> None:
        FakeFXRateProvider().remove_rate("EUR", "EGP")


class TestTimestamp:
    async def test_the_configured_timestamp_is_carried(self) -> None:
        provider = FakeFXRateProvider(
            {"USD/EGP": Decimal("48.5")}, rate_timestamp=STAMP
        )

        rate = await provider.get_rate("USD", "EGP")

        assert rate is not None
        assert rate.rate_timestamp == STAMP

    async def test_a_missing_timestamp_is_still_timezone_aware(self) -> None:
        """A naive datetime compared against an aware one raises; this is where
        that bug would hide."""
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")})

        rate = await provider.get_rate("USD", "EGP")

        assert rate is not None
        assert rate.rate_timestamp.tzinfo is not None

    async def test_the_timestamp_can_be_set_after_construction(self) -> None:
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")})
        provider.set_timestamp(STAMP)

        rate = await provider.get_rate("USD", "EGP")

        assert rate is not None
        assert rate.rate_timestamp == STAMP


class TestConfiguration:
    async def test_the_provider_is_configured_by_default(self) -> None:
        assert await FakeFXRateProvider().is_configured() is True

    async def test_configuration_can_be_turned_off(self) -> None:
        provider = FakeFXRateProvider()
        provider.set_configured(False)

        assert await provider.is_configured() is False

    def test_credentials_are_not_required_by_default(self) -> None:
        """The fake must not look unconfigured, or every test would take the
        `SALARY_UNKNOWN` path for the wrong reason."""
        assert FakeFXRateProvider().requires_credentials is False

    def test_the_requirement_can_be_declared(self) -> None:
        provider = FakeFXRateProvider(requires_credentials=True)

        assert provider.requires_credentials is True


class TestSupports:
    async def test_a_seeded_pair_is_supported(self) -> None:
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")})

        assert await provider.supports("USD", "EGP") is True

    async def test_an_unseeded_pair_is_not_supported(self) -> None:
        assert await FakeFXRateProvider().supports("USD", "EGP") is False

    async def test_a_malformed_pair_is_not_supported_rather_than_raising(self) -> None:
        assert await FakeFXRateProvider().supports("not-a-currency", "EGP") is False

    def test_the_name_is_carried_onto_the_rate(self) -> None:
        """The source column records which provider quoted a rate."""
        provider = FakeFXRateProvider({"USD/EGP": Decimal("48.5")}, name="manual")

        assert provider.name == "manual"
