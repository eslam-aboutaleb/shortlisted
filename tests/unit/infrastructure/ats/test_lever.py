"""The Lever adapter (spec §24, §94).

Lever apply pages live on `*.lever.co`. The adapter
centralises Lever's selector knowledge: its unprefixed
control ids, in one class-level map. Extraction produces
the same `ApplicationForm` contract as the generic adapter.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from app.domain.ats.form import ResolutionStrategy
from app.domain.ports import ApplicationField, FieldKind
from app.infrastructure.ats.base import guard_selector
from app.infrastructure.ats.lever import LeverAdapter

from tests.fake_ats.server import serve_fake_ats
from tests.unit.infrastructure.ats.conftest import FakePage, free_port

pytestmark = pytest.mark.unit


@pytest.fixture
async def fake_ats() -> AsyncIterator[str]:
    """The local fake ATS, on a port no other run can hold."""
    with serve_fake_ats(free_port()) as base_url:
        yield base_url


async def _page(base_url: str, path: str) -> FakePage:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{base_url}{path}")
    response.raise_for_status()
    return FakePage(response.text)


def _field(name: str) -> ApplicationField:
    """A field shaped like the extractor would produce it."""
    return ApplicationField(
        field_id=name,
        name=name,
        label=name.replace("_", " ").title(),
        kind=FieldKind.TEXT,
        required=True,
    )


class TestLeverCanHandle:
    async def test_matches_lever_hosts(self) -> None:
        adapter = LeverAdapter()
        assert adapter.can_handle("https://jobs.lever.co/example/123")
        assert adapter.can_handle("https://example.lever.co/jobs/123")
        assert adapter.can_handle("https://lever.co/")

    async def test_rejects_other_platforms(self) -> None:
        adapter = LeverAdapter()
        assert not adapter.can_handle("https://boards.greenhouse.io/jobs/1")
        assert not adapter.can_handle("https://example.ashbyhq.com/jobs/1")
        assert not adapter.can_handle("https://example.workday.com/jobs/1")
        assert not adapter.can_handle("https://example.com/apply")


class TestLeverExtraction:
    async def test_extraction_produces_the_application_form_contract(
        self, fake_ats: str
    ) -> None:
        form = await LeverAdapter().extract_form(
            await _page(fake_ats, "/lever/apply"), step_index=0
        )

        assert form.step_index == 0
        assert form.submit_label == "Submit Application"
        assert form.next_label is None
        assert form.is_final_step is True
        assert [field.field_id for field in form.fields] == [
            "name",
            "email",
            "phone",
            "employmentType",
            "comments",
        ]

    async def test_fields_carry_full_metadata(self, fake_ats: str) -> None:
        form = await LeverAdapter().extract_form(
            await _page(fake_ats, "/lever/apply"), step_index=0
        )
        by_id = {field.field_id: field for field in form.fields}

        assert by_id["name"].label == "Full name"
        assert by_id["name"].kind is FieldKind.TEXT
        assert by_id["name"].required is True
        assert by_id["email"].kind is FieldKind.EMAIL
        assert by_id["phone"].kind is FieldKind.PHONE
        assert by_id["employmentType"].kind is FieldKind.SELECT
        assert by_id["employmentType"].select_options == (
            "Full-time",
            "Part-time",
        )
        assert by_id["comments"].kind is FieldKind.TEXTAREA

    async def test_the_confirmation_page_is_detected(self, fake_ats: str) -> None:
        assert (
            await LeverAdapter().detect_submission(
                await _page(fake_ats, "/lever/submitted")
            )
            is True
        )


class TestLeverSelectorStrategy:
    async def test_platform_selectors_are_centralised_and_guarded(self) -> None:
        adapter = LeverAdapter()
        assert adapter.FIELD_SELECTORS != {}
        for selector in adapter.FIELD_SELECTORS.values():
            assert guard_selector(selector) == selector

    async def test_the_platform_selector_resolves_when_labels_miss(self) -> None:
        page = FakePage("<html></html>")
        page.will_find("locator", "#name")
        adapter = LeverAdapter()
        # A generated id: the ID strategy is skipped, so the
        # centralised platform map is what resolves the field.
        field = ApplicationField(
            field_id="q7f3e2d1c0",
            name="name",
            label="Name",
            kind=FieldKind.TEXT,
            required=True,
        )

        resolution = adapter.resolve_field(page, field)

        assert resolution.resolved is True
        assert resolution.strategy is ResolutionStrategy.PLATFORM
        assert resolution.selector == "#name"
