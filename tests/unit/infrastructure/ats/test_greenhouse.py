"""The Greenhouse adapter (spec §24, §94).

Greenhouse apply pages live on `*.greenhouse.io`. The adapter
centralises Greenhouse's selector knowledge: the predictable
`application_`-prefixed ids, in one class-level map. Extraction
must produce the same `ApplicationForm` contract as the generic
adapter - the platform adapter is a selector strategy, not a
different extraction.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from tests.fake_ats.server import serve_fake_ats
from tests.unit.infrastructure.ats.conftest import FakePage

from app.domain.ats.form import ResolutionStrategy
from app.domain.ports import ApplicationField, FieldKind
from app.infrastructure.ats.base import guard_selector
from app.infrastructure.ats.greenhouse import GreenhouseAdapter

pytestmark = pytest.mark.unit


@pytest.fixture
async def fake_ats() -> AsyncIterator[str]:
    """The local fake ATS, on a port no other run can hold."""
    with serve_fake_ats() as base_url:
        yield base_url


async def _page(base_url: str, path: str) -> FakePage:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{base_url}{path}")
    response.raise_for_status()
    return FakePage(response.text)


def _field(name: str) -> ApplicationField:
    """A field shaped like the extractor would produce it."""
    return ApplicationField(
        field_id=f"application_{name}",
        name=name,
        label=name.replace("_", " ").title(),
        kind=FieldKind.TEXT,
        required=True,
    )


class TestGreenhouseCanHandle:
    async def test_matches_greenhouse_hosts(self) -> None:
        adapter = GreenhouseAdapter()
        assert adapter.can_handle("https://boards.greenhouse.io/example/jobs/123")
        assert adapter.can_handle("https://example.greenhouse.io/jobs/123")
        assert adapter.can_handle("https://greenhouse.io/")

    async def test_rejects_other_platforms(self) -> None:
        adapter = GreenhouseAdapter()
        assert not adapter.can_handle("https://example.lever.co/jobs/1")
        assert not adapter.can_handle("https://example.ashbyhq.com/jobs/1")
        assert not adapter.can_handle("https://example.workday.com/jobs/1")
        assert not adapter.can_handle("https://example.com/apply")


class TestGreenhouseExtraction:
    async def test_extraction_produces_the_application_form_contract(
        self, fake_ats: str
    ) -> None:
        form = await GreenhouseAdapter().extract_form(
            await _page(fake_ats, "/greenhouse/apply"), step_index=0
        )

        assert form.step_index == 0
        assert form.next_label == "Continue"
        assert form.is_final_step is False
        assert [field.field_id for field in form.fields] == [
            "application_first_name",
            "application_last_name",
            "application_email",
            "application_phone",
            "contact_method",
        ]

    async def test_fields_carry_full_metadata(self, fake_ats: str) -> None:
        form = await GreenhouseAdapter().extract_form(
            await _page(fake_ats, "/greenhouse/apply"), step_index=0
        )
        first_name = form.fields[0]

        assert first_name.name == "first_name"
        assert first_name.label == "First name"
        assert first_name.kind is FieldKind.TEXT
        assert first_name.required is True
        assert first_name.section == "Your details"
        assert first_name.selector == "#application_first_name"
        assert first_name.metadata["autocomplete"] == "given-name"

    async def test_a_radio_group_carries_its_options(self, fake_ats: str) -> None:
        form = await GreenhouseAdapter().extract_form(
            await _page(fake_ats, "/greenhouse/apply"), step_index=0
        )
        contact = form.fields[4]

        assert contact.kind is FieldKind.RADIO
        assert contact.name == "contact_method"
        assert contact.radio_options == ("Email", "Phone")
        assert contact.options == ("Email", "Phone")
        # The email radio is checked, so the form currently
        # holds the value "email".
        assert contact.current_value == "email"
        assert contact.section == "Preferred contact method"

    async def test_a_radio_group_is_filled_by_option_label(self) -> None:
        group = 'input[type="radio"][name="contact_method"]'
        page = FakePage("<html></html>")
        page.will_radio(group, [("Email", "email"), ("Phone", "phone")])
        adapter = GreenhouseAdapter()
        field = ApplicationField(
            field_id="contact_method",
            name="contact_method",
            label="Preferred contact method",
            kind=FieldKind.RADIO,
            required=False,
            radio_options=("Email", "Phone"),
        )

        await adapter.fill_field(page, field, "Phone")

        assert page.actions == [("check", f"{group}.nth(1)", None)]

    async def test_the_confirmation_page_is_detected(self, fake_ats: str) -> None:
        assert (
            await GreenhouseAdapter().detect_submission(
                await _page(fake_ats, "/greenhouse/submitted")
            )
            is True
        )


class TestGreenhouseSelectorStrategy:
    async def test_platform_selectors_are_centralised_and_guarded(self) -> None:
        adapter = GreenhouseAdapter()
        assert adapter.FIELD_SELECTORS != {}
        for selector in adapter.FIELD_SELECTORS.values():
            assert guard_selector(selector) == selector

    async def test_the_platform_selector_resolves_when_labels_miss(self) -> None:
        page = FakePage("<html></html>")
        page.will_find("locator", "#application_first_name")
        adapter = GreenhouseAdapter()
        # A generated id: the ID strategy is skipped, so the
        # centralised platform map is what resolves the field.
        field = ApplicationField(
            field_id="q7f3e2d1c0",
            name="first_name",
            label="First name",
            kind=FieldKind.TEXT,
            required=True,
        )

        resolution = await adapter.resolve_field(page, field)

        assert resolution.resolved is True
        assert resolution.strategy is ResolutionStrategy.PLATFORM
        assert resolution.selector == "#application_first_name"
