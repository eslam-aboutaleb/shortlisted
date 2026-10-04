"""The ATS adapter registry (spec §24, §58).

Resolution is first-match in registration order, with the
generic adapter as the fallback when nothing claims the URL.
A host pattern may be claimed by exactly one adapter: two
adapters for the same pattern is a composition error,
because which one would win would be an accident of
registration order.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import pytest

from app.domain.common.errors import PermanentError
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    InterruptReason,
)
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.ats.greenhouse import GreenhouseAdapter
from app.infrastructure.ats.lever import LeverAdapter
from app.infrastructure.ats.registry import ATSAdapterRegistry
from app.infrastructure.ats.workday import WorkdayAdapter

pytestmark = pytest.mark.unit


class _StubAdapter:
    """A minimal ATSAdapter stand-in with configurable hosts."""

    def __init__(self, name: str, *host_patterns: str) -> None:
        self.name = name
        self.host_patterns = host_patterns
        self.capabilities = frozenset({"fill", "navigate"})

    def can_handle(self, url: str) -> bool:
        host = urlparse(url).hostname or ""
        return any(
            host == pattern or host.endswith(f".{pattern}")
            for pattern in self.host_patterns
        )

    async def detect_application(self, page: Any) -> bool:
        return True

    async def detect_auth_requirement(self, page: Any) -> InterruptReason | None:
        return None

    async def detect_captcha(self, page: Any) -> bool:
        return False

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return ApplicationForm(step_index=step_index)

    async def fill_field(
        self, page: Any, field: ApplicationField, answer: str
    ) -> None:
        return None

    async def navigate_next(self, page: Any) -> bool:
        return False

    async def detect_submission(self, page: Any) -> bool:
        return False


class TestResolution:
    async def test_the_first_matching_adapter_wins(self) -> None:
        registry = ATSAdapterRegistry()
        greenhouse = GreenhouseAdapter()
        lever = LeverAdapter()
        registry.register_ats(greenhouse)
        registry.register_ats(lever)

        assert (
            registry.ats_for("https://boards.greenhouse.io/example/jobs/1")
            is greenhouse
        )
        assert registry.ats_for("https://jobs.lever.co/example/1") is lever

    async def test_registration_order_decides_between_overlapping_adapters(
        self,
    ) -> None:
        registry = ATSAdapterRegistry()
        broad = _StubAdapter("broad", "example.com")
        narrow = _StubAdapter("narrow", "sub.example.com")
        registry.register_ats(broad)
        registry.register_ats(narrow)

        # Both adapters claim the URL; the first
        # registered one wins.
        assert registry.ats_for("https://sub.example.com/apply") is broad

    async def test_the_generic_adapter_is_the_fallback(self) -> None:
        registry = ATSAdapterRegistry()
        registry.register_ats(GreenhouseAdapter())

        fallback = registry.ats_for("https://unknown.example.com/apply")

        assert isinstance(fallback, GenericATSAdapter)

    async def test_every_platform_adapter_is_resolvable(self) -> None:
        registry = ATSAdapterRegistry()
        for adapter in (
            GreenhouseAdapter(),
            LeverAdapter(),
            WorkdayAdapter(),
        ):
            registry.register_ats(adapter)

        assert isinstance(
            registry.ats_for("https://example.workday.com/jobs/1"), WorkdayAdapter
        )
        assert isinstance(
            registry.ats_for("https://example.ashbyhq.com/jobs/1"),
            GenericATSAdapter,  # Ashby is not registered here
        )


class TestRegistrationErrors:
    async def test_registering_two_adapters_for_the_same_pattern_is_an_error(
        self,
    ) -> None:
        registry = ATSAdapterRegistry()
        registry.register_ats(GreenhouseAdapter())

        with pytest.raises(PermanentError) as excinfo:
            registry.register_ats(_StubAdapter("impostor", "greenhouse.io"))

        assert excinfo.value.details["pattern"] == "greenhouse.io"
        assert excinfo.value.details["claimed_by"] == "greenhouse"

    async def test_a_duplicate_name_is_an_error(self) -> None:
        registry = ATSAdapterRegistry()
        registry.register_ats(GreenhouseAdapter())

        with pytest.raises(PermanentError):
            registry.register_ats(GreenhouseAdapter())

    async def test_a_rejected_registration_stores_nothing(self) -> None:
        registry = ATSAdapterRegistry()
        registry.register_ats(GreenhouseAdapter())

        with pytest.raises(PermanentError):
            registry.register_ats(_StubAdapter("impostor", "greenhouse.io"))

        assert [adapter.name for adapter in registry.adapters()] == ["greenhouse"]


class TestListing:
    async def test_adapters_are_listed_in_registration_order(self) -> None:
        registry = ATSAdapterRegistry()
        greenhouse = GreenhouseAdapter()
        lever = LeverAdapter()
        workday = WorkdayAdapter()
        registry.register_ats(greenhouse)
        registry.register_ats(lever)
        registry.register_ats(workday)

        assert registry.adapters() == (greenhouse, lever, workday)

    async def test_the_generic_fallback_is_not_listed(self) -> None:
        registry = ATSAdapterRegistry()
        registry.register_ats(GreenhouseAdapter())

        adapters = registry.adapters()

        assert len(adapters) == 1
        assert isinstance(adapters[0], GreenhouseAdapter)
